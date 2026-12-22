"""A review comment on a draft train that was closed without merging is carried to the member Task's own pull request.

A draft train's open comments are owed by the member that changed the commented file (train_threads). When the train is
closed unmerged, its thread can no longer be answered where it stands. Each comment a member still owed is carried to that
member's own pull request as a new review thread that holds the original text, its author and its [R#] marker; the member's
developer answers it there, or the Governor rules, by the usual comment-round path. The process never resolves a carried
comment with a reason of its own. The dead thread is then answered with where its comment went, and resolved.

Placement, by the member's own diff and never by the train's line number (other members move lines):
- the commented code is found in the member's diff by its content: a comment on that line;
- the file is in the member's change but the code is not found: a comment on the file;
- the file is not in the member's change (an interaction or train-only file): a general comment on the pull request that
  names the file and the line.

Exactly once: before anything is written the journal holds an entry for the dead thread (`deadTrainCarry`, keyed by its node
id), the carried text holds the same id as a hidden marker, and each step done (posted, answered, resolved) is recorded as it
completes. A pass that runs again, a restart, or a step that failed after the one before it worked, continues where the entry
stands and finds what is already posted by its marker. A failed read or write leaves the comment owed and is tried again after
a wait of 60 seconds that doubles to 1800, with a process fault naming the thread from the third failure. A line GitHub
refuses (HTTP 422: it is not in the diff) is placed on the file, then as a general comment, and is never tried forever."""
import datetime
import re
import subprocess
import sys
import time

from .dispatch import Refused,check_epoch
from .journal import Conflict
from .review_threads import CARRIED,SETTLED,carried_into
from .security_threads import ANSWERED,RESOLVE
from .tracker import query

FAILURES=(Refused,OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError)
REPLY="""mutation($id:ID!,$body:String!){addPullRequestReviewThreadReply(input:{pullRequestReviewThreadId:$id,body:$body}){comment{id}}}"""
THREAD="""query($id:ID!,$after:String){node(id:$id){... on PullRequestReviewThread{id isResolved
  first:comments(first:1){nodes{body diffHunk author{login}}} last:comments(last:1){nodes{body}}
  all:comments(first:100,after:$after){pageInfo{hasNextPage endCursor} nodes{body createdAt author{login}}}}}}"""
# The most comments of one thread that are read; a longer thread may hold a reviewer's reply that is not seen.
READ_MOST=300
HUNK=re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
MARKER=CARRIED+"%s -->"
CARRIED_SAID="This draft train was closed without merging."
OWN_SAID=ANSWERED.split("%s")[0]
TRIVIAL=3
FIRST_WAIT=60
LAST_WAIT=1800
FAULT_AT=3
RECHECK=600
MARKED="""query($owner:String!,$repo:String!,$number:Int!,$after:String){repository(owner:$owner,name:$repo){
  pullRequest(number:$number){reviewThreads(first:50,after:$after){pageInfo{hasNextPage endCursor}
    nodes{id isResolved path line first:comments(first:1){nodes{body url}}}}}}}"""


def new_side(patch):
    """[(new line number, text)] of the lines of a patch that exist in the new file: added and unchanged ones."""
    rows,number=[],None
    for line in (patch or "").split("\n"):
        found=HUNK.match(line)
        if found:
            number=int(found.group(1))
        elif number is not None and line[:1] in ("+"," ",""):
            rows.append((number,line[1:]))
            number+=1
        elif line[:1]=="\\":
            continue
    return rows


def line_in(patch,hunk):
    """The new-file line of the member's diff that holds the code the hunk ends on, or None. The last lines of the hunk
    are looked for in the member's diff as one run, then fewer, until exactly one place matches."""
    wanted=[text for _,text in new_side(hunk)]
    if not wanted:
        return None
    mine=new_side(patch)
    for size in range(min(3,len(wanted)),0,-1):
        tail=wanted[-size:]
        if size==1 and len(tail[0].strip())<TRIVIAL:
            return None
        places=[mine[index+size-1][0] for index in range(len(mine)-size+1)
                if [text for _,text in mine[index:index+size]]==tail]
        if len(places)==1:
            return places[0]
    return None


def note_closed(store,number,*,clock=time.time):
    """Record in the journal that the process itself closed this draft train without merging, so that the next publication
    pass carries its members' owed comments at once (`rushed`) instead of after the draft-train cache and each pull
    request's wait. A train a human closes on GitHub is not recorded: it is found at the usual cadence."""
    for _ in range(8):
        tip,live=store.read()
        entry=live.setdefault("deadTrainClosed",{}).setdefault(str(number),{})
        if entry.get("state") in ("closed","merged"):
            return
        entry.update(state="closed",at=int(clock()))
        try:
            store.append(tip,live)
            return
        except Conflict:
            continue
    raise Conflict("a closed train needs journal reconciliation")


def closed_unseen(state):
    """The draft trains the process closed whose members' pull requests have not been read since."""
    return {int(number) for number,entry in (state.get("deadTrainClosed") or {}).items()
            if entry.get("state")=="closed" and not entry.get("seen")}


def rushed(state,pr,trains):
    """Whether this pull request owes a comment of one of these trains: it is a member the closing concerns."""
    return any((row.get("train") or {}).get("pr") in trains
               for row in ((state.get("reviewThreads") or {}).get(str(pr)) or {}).get("threads",[]))


def seen_closed(store,trains):
    """The pass has read the members of these closed trains: the rush ends, and the usual cadence follows."""
    for _ in range(8):
        tip,live=store.read()
        rows=live.get("deadTrainClosed") or {}
        left=[number for number in trains if rows.get(str(number),{}).get("state")=="closed" and not rows[str(number)].get("seen")]
        if not left:
            return
        for number in left:
            rows[str(number)]["seen"]=True
        try:
            store.append(tip,live)
            return
        except Conflict:
            continue


def pending(state,entry,dead,storage):
    """Whether the Task that owes this carried comment is still on an answer to it: a developer out or sent after it, or a
    packet naming it (or the thread it was carried to) that the closing path has not closed."""
    from .review_threads import answering_actions
    key=str(entry.get("issue"))
    task=(state.get("tasks") or {}).get(key) or (state.get("migrationInventory") or {}).get(key)
    if task is None:
        return False
    if task.get("active") or task.get("correction") or task.get("gateCorrection") or task.get("threadRider"):
        return True
    if storage is None or key not in (state.get("tasks") or {}):
        return False
    names={dead,(entry.get("posted") or {}).get("thread")}
    return any({row.get("thread"),row.get("via")}&names for _,packet,_ in answering_actions(state,int(key),task,storage)
               for row in packet["threads"])


def prune(store,owned_prs,shut,storage,*,snapshot=None):
    """Forget what the carrying kept of comments that can no longer matter: those of a pull request that merged or closed (it
    is no longer owned, or its read says so), each carried comment that is replied, resolved and no longer on any packet of
    its Task, and a closed train's mark once no comment of it is kept. Nothing is written when there is nothing to forget."""
    for _ in range(8):
        tip,live=store.read()
        if snapshot is not None:
            check_epoch(live,snapshot["epoch"])
        carry,seen,marks=live.get("deadTrainCarry") or {},live.get("deadTrainSeen") or {},live.get("deadTrainClosed") or {}
        gone=lambda pr: pr is not None and (pr not in owned_prs or pr in shut)
        drop=[dead for dead,entry in carry.items()
              if gone(entry.get("pr")) or (entry.get("replied") and entry.get("resolved") and not pending(live,entry,dead,storage))]
        forget=[dead for dead,entry in seen.items() if gone(entry.get("pr"))]
        left={entry.get("train") for dead,entry in carry.items() if dead not in drop}
        spent=[train for train,entry in marks.items()
               if (entry.get("state")=="closed" and entry.get("seen") and int(train) not in left)
               or (entry.get("state")=="merged" and entry.get("issues") and not any(gone_task(live,owned_prs,issue) is False
                                                                                    for issue in entry["issues"]))]
        if not (drop or forget or spent):
            return
        for dead in drop:
            carry.pop(dead)
        for dead in forget:
            seen.pop(dead)
        for train in spent:
            marks.pop(train)
        for name in ("deadTrainCarry","deadTrainSeen","deadTrainClosed"):
            if name in live and not live[name]:
                live.pop(name)
        try:
            store.append(tip,live)
            return
        except Conflict:
            continue


def gone_task(state,owned_prs,issue):
    """False while the Task of this issue still owns an open pull request."""
    pr=((state.get("tasks") or {}).get(str(issue)) or {}).get("publication",{}).get("pr")
    return pr not in owned_prs


def read_pull(binding,train,*,read=query):
    return read(["api",f'repos/{binding["slug"]}/pulls/{train}'])


def original_of(thread,*,read=query):
    """What the dead thread's first comment said: {body, hunk, author, last}, or None when the thread is resolved or gone."""
    node=((read(["api","graphql","-f","query="+THREAD,"-f","id="+thread]).get("data") or {}).get("node")) or {}
    first=((node.get("first") or {}).get("nodes") or [None])[0]
    if node.get("id")!=thread or node.get("isResolved") or not first:
        return None
    last=((node.get("last") or {}).get("nodes") or [first])[0]
    # What was said on the thread after its first comment, in order, except the process's own notes of where it went.
    page=node.get("all") or {}
    said=list(page.get("nodes") or [])
    while (page.get("pageInfo") or {}).get("hasNextPage") is True and len(said)<READ_MOST:
        cursor=page["pageInfo"].get("endCursor")
        if not isinstance(cursor,str) or not cursor:
            break
        page=((read(["api","graphql","-f","query="+THREAD,"-f","id="+thread,"-f","after="+cursor]).get("data") or {}).get("node") or {}).get("all") or {}
        said+=page.get("nodes") or []
    # A thread that goes on past what was read may hold a reply that was not.
    more=(page.get("pageInfo") or {}).get("hasNextPage") is True
    said=said[1:]
    # The process's own notes (where the comment went, the developer's confirmed reason it posted) are not a reviewer's reply.
    said=[row for row in said if not (row.get("body") or "").startswith((CARRIED_SAID,OWN_SAID))]
    replies=[((row.get("author") or {}).get("login") or "a reviewer",row.get("body") or "") for row in said]
    return dict(body=first["body"],hunk=first.get("diffHunk") or "",author=(first.get("author") or {}).get("login"),last=last["body"],
                replies=replies,more=more,times=[written_at(row.get("createdAt")) for row in said])


def written_at(text):
    """When a comment was written, in epoch seconds; infinity when GitHub's text of it cannot be read, so that it is never
    taken for older than an answer."""
    try:
        return datetime.datetime.fromisoformat(str(text).replace("Z","+00:00")).timestamp()
    except ValueError:
        return float("inf")


def member_files(binding,pr,*,read=query):
    pages=read(["api","--paginate","--slurp",f'repos/{binding["slug"]}/pulls/{pr}/files?per_page=100'])
    return {row["filename"]:row.get("patch") for page in pages for row in page}


def also_changed(binding,train_pull,pr,path,*,read=query,cache=None):
    """The other members of the train whose change holds this file. A member's files are read once for the pass: `cache`
    holds them, keyed as the carrier keeps its own."""
    from .train_cleanup import members
    cache={} if cache is None else cache
    found=[]
    for other in members(train_pull.get("body")):
        if other==pr:
            continue
        if ("files",other) not in cache:
            cache[("files",other)]=member_files(binding,other,read=read)
        if path in cache[("files",other)]:
            found.append(other)
    return found


def said_on(original):
    """The comment and what was said on its thread after it, as the member's developer is told it."""
    return original["body"]+"".join(f"\n\n{name}: {text}" for name,text in original.get("replies") or [])


def text_of(train,row,original,placed,others):
    """What is posted on the member's pull request, with the hidden marker that makes the carrying happen once."""
    where=f"{row['path']}, line {row['line']}" if row.get("line") else row["path"]
    parts=[f"Carried from train #{train}, by {row['author']}: {original['body']}",""]
    if original.get("replies"):
        parts+=["Said on the train's thread after it:"]+[f"- {name}: {text}" for name,text in original["replies"]]+[""]
    if placed=="general":
        parts.append(f"This comment was made on {row['path']}, line {row.get('line')}, of draft train #{train}, which was closed "
                     f"without merging. {row['path']} is not in this pull request's change, so it is posted here.")
    else:
        parts.append(f"(Made on {where} of draft train #{train}, which was closed without merging.)")
    if others:
        parts.append(f"{row['path']} is also changed by pull request "+", ".join(f"#{number}" for number in others)+".")
    return "\n".join(parts)+"\n\n"+MARKER%row["thread"]


def marked_thread(binding,pr,dead,*,read=query):
    """The thread of the member's pull request that already carries this dead thread, resolved or not, or None."""
    owner,repo=binding["slug"].split("/")
    args=["api","graphql","-f","query="+MARKED,"-f","owner="+owner,"-f","repo="+repo,"-F","number="+str(pr)]
    cursor,cursors=None,set()
    while True:
        reply=read(args+(["-f","after="+cursor] if cursor else []))
        if reply.get("errors"):
            raise Refused("GitHub returned incomplete review threads")
        page=reply["data"]["repository"]["pullRequest"]["reviewThreads"]
        for node in page["nodes"]:
            first=((node.get("first") or {}).get("nodes") or [{}])[0]
            if MARKER%dead in (first.get("body") or ""):
                return dict(thread=node["id"],resolved=node["isResolved"],line=node["line"],url=first.get("url"))
        info=page["pageInfo"]
        if info["hasNextPage"] is not True:
            return None
        cursor=info["endCursor"]
        if not isinstance(cursor,str) or not cursor or cursor in cursors:
            raise Refused("incomplete review thread pagination")
        cursors.add(cursor)


def marked_general(binding,pr,dead,*,read=query):
    """The general comment of the member's pull request that already carries this dead thread, or None."""
    pages=read(["api","--paginate","--slurp",f'repos/{binding["slug"]}/issues/{pr}/comments?per_page=100'])
    for page in pages:
        for comment in page:
            if MARKER%dead in (comment.get("body") or ""):
                return dict(url=comment.get("html_url"),id=comment.get("id"),body=comment.get("body") or "")
    return None


def refused(error):
    return getattr(error,"status",None)==422


def post(binding,pr,head,row,original,files,others,train,*,read=query):
    """The comment on the member's pull request that carries the dead thread: found by its marker when an earlier step
    already posted it, else posted now. Returns (the row the member's Task owes or None when it is resolved already, where)."""
    slug,path,dead=binding["slug"],row["path"],row["thread"]
    line=line_in(files[path],original.get("hunk")) if path in files and original.get("hunk") else None
    where="general" if path not in files else "line" if line else "file"
    base={key:value for key,value in row.items() if key not in ("train","digest")}
    found,made=None,None
    while True:
        # What an earlier step already posted, a thread or a general comment, is found by its marker before every post.
        found=marked_thread(binding,pr,dead,read=read)
        if found is not None:
            where="line" if found.get("line") else "file"
            break
        found=marked_general(binding,pr,dead,read=read)
        if found is not None:
            where="general"
            break
        body=text_of(train,row,original,where,others)
        try:
            if where=="general":
                made=read(["api","--method","POST",f"repos/{slug}/issues/{pr}/comments","-f","body="+body])
            else:
                flags=["-F","line="+str(line),"-f","side=RIGHT"] if where=="line" else ["-f","subject_type=file"]
                read(["api","--method","POST",f"repos/{slug}/pulls/{pr}/comments","-f","body="+body,"-f","commit_id="+head,
                      "-f","path="+path,*flags])
            break
        except FAILURES as error:
            if not refused(error) or where=="general":
                raise
            where="file" if where=="line" else "general"
    if found is None:
        found=dict(url=made.get("html_url"),id=made.get("id")) if where=="general" else marked_thread(binding,pr,dead,read=read)
        if found is None:
            raise Refused("a carried review comment was not found on its pull request")
    if where=="general":
        # The general comment has its own identity and its own text: the dead thread is not its row.
        return dict(base,general=True,thread="general-%s"%found["id"],commentId=found["id"],dead=dead,url=found["url"],
                    body=said_on(original)),where
    if found["resolved"]:
        return None,where
    return dict(base,thread=found["thread"],line=found["line"],url=found["url"]),where


class Carrier:
    """The carrying of one publication pass: the journal, its fence, the clock and where to say what failed."""
    def __init__(self,store,snapshot,enabled,*,clock=time.time,out=None,storage=None):
        self.store,self.snapshot,self.enabled,self.clock,self.out,self.storage=store,snapshot,enabled,clock,out,storage

    def fence(self):
        tip,live=self.store.read()
        check_epoch(live,self.snapshot["epoch"])
        if not self.enabled() or live["owner"]!=self.snapshot["owner"]:
            raise Refused("review comment carrying lost its owner")
        return live

    def write(self,dead,**fields):
        """Record what is known of one dead thread in the journal, before the step that depends on it."""
        return self.put("deadTrainCarry",dead,**fields)

    def put(self,section,name,**fields):
        for _ in range(8):
            tip,live=self.store.read()
            check_epoch(live,self.snapshot["epoch"])
            if not self.enabled() or live["owner"]!=self.snapshot["owner"]:
                raise Refused("review comment carrying lost its owner")
            entry=live.setdefault(section,{}).setdefault(name,{})
            if all(entry.get(key)==value for key,value in fields.items()):
                return entry
            entry.update(fields)
            try:
                self.store.append(tip,live)
                return entry
            except Conflict:
                continue
        raise Conflict("review comment carrying needs journal reconciliation")

    def failed(self,binding,key,pr,train,dead,entry,error):
        fails=entry.get("fails",0)+1
        wait=min(LAST_WAIT,FIRST_WAIT*2**(fails-1))
        self.write(dead,fails=fails,retryAt=self.clock()+wait)
        if fails>=FAULT_AT:
            from .seat_yield import fault
            print(f"Process fault: review comment {dead} of draft train #{train} (closed without merging) could not be carried to "
                  f"PR #{pr} of Task #{key} after {fails} tries: {fault(error)} {' '.join(str(error).split())[:200]}; "
                  f"tried again in {wait} s",file=self.out or sys.stderr,flush=True)

    def answered(self,key,posted,state):
        """Whether the developer's answer to a general comment carried to this Task's pull request is recorded."""
        task=(state.get("tasks") or {}).get(str(key)) or (state.get("migrationInventory") or {}).get(str(key)) or {}
        return bool(posted and posted.get("general") and posted["thread"] in (task.get("generalSettled") or []))

    def owes(self,key,entry,state):
        """What the member still owes for this entry: its carried row, or None once resolved or answered."""
        posted=entry.get("posted")
        if not posted or posted.get("resolved") or self.answered(key,posted,state):
            return None
        return posted

    def one(self,binding,key,pr,head,row,pulls,state):
        """The row the member owes in place of this train row, or None when nothing is owed for it."""
        dead,train=row["thread"],row["train"]["pr"]
        entry=(state.get("deadTrainCarry") or {}).get(dead,{})
        if entry.get("retryAt",0)>self.clock():
            return self.owes(key,entry,state) if entry.get("posted") else row
        posted=entry.get("posted")
        if posted and posted.get("general") and entry.get("replied") and not entry.get("resolved") and not self.answered(key,posted,state):
            # Carried, and waiting for the developer's answer: nothing is read or written until it is recorded.
            return posted
        try:
            if train not in pulls:
                pulls[train]=read_pull(binding,train)
            pull=pulls[train]
            if (pull.get("merged") or pull.get("merged_at")) and (state.get("deadTrainClosed") or {}).get(str(train),{}).get("state")!="merged":
                self.put("deadTrainClosed",str(train),state="merged",
                         issues=sorted({*(state.get("deadTrainClosed") or {}).get(str(train),{}).get("issues",[]),int(key)}))
            if not entry.get("posted") and not (pull.get("state")=="closed" and not pull.get("merged") and not pull.get("merged_at")):
                return None
            original=None
            if not (entry.get("posted") and entry.get("replied")):
                original=original_of(dead)
            if not entry.get("posted"):
                if original is None:
                    return None
                answer=self.answer_of(binding,key,dead,state,head,original)
                if answer and answer[2]:
                    # The member's developer answered this comment already: it is not owed a second time. The dead thread is
                    # told the answer and resolved.
                    entry=self.write(dead,pr=pr,issue=int(key),train=train,posted=dict(row,resolved=True,train=None),where="answered",
                                     answeredBy=f"{answer[0][:12]}: {answer[1]}",fails=0,retryAt=0)
                else:
                    if answer:
                        # Answered, but not as the closing path would have closed the real thread (the head is not on the pull
                        # request, a reason no review confirmed, a reviewer's later reply): it is owed, with that answer in its text.
                        original=dict(original,replies=original["replies"]+[("the member's developer",
                                      f"answered at {answer[0][:12]}: {answer[1]}")])
                    if ("files",pr) not in pulls:
                        pulls[("files",pr)]=member_files(binding,pr)
                    files=pulls[("files",pr)]
                    others=also_changed(binding,pull,pr,row["path"],cache=pulls) if row["path"] in files else []
                    # A comment carried because a reviewer wrote after the answer is not answered by it: review_threads does not
                    # map the old packet onto it, so it is sent to the developer as a new comment.
                    renewed=bool(answer and answer[3])
                    self.write(dead,pr=pr,issue=int(key),train=train,renewed=renewed)
                    self.fence()
                    owed,where=post(binding,pr,head,row,original,files,others,train)
                    entry=self.write(dead,posted=owed or dict(row,resolved=True,train=None),where=where,fails=0,retryAt=0)
                    if owed and not renewed:
                        self.repoint(key,dead,owed,original)
            if not entry.get("replied"):
                link=entry["posted"].get("url")
                say=(f"{CARRIED_SAID} Its comment was answered by the member's developer, at {entry['answeredBy']}"
                     if entry.get("answeredBy") else
                     f"{CARRIED_SAID} Its comment is carried to {link}, where it is answered.")
                if original is None or original["last"]!=say:
                    self.fence()
                    query(["api","graphql","-f","query="+REPLY,"-f","id="+dead,"-f","body="+say])
                entry=self.write(dead,replied=True)
            if entry["posted"].get("general"):
                # A general comment is not a thread: the dead thread stays open until the developer's answer to the carried
                # finding is recorded, and is resolved only then.
                if not self.answered(key,entry["posted"],self.store.read()[1]):
                    return entry["posted"]
                if not entry.get("marked"):
                    self.fence()
                    self.mark_answered(binding,pr,dead,entry["posted"])
                    entry=self.write(dead,marked=True)
            if not entry.get("resolved"):
                self.fence()
                if query(["api","graphql","-f","query="+RESOLVE,"-f","id="+dead]).get("errors"):
                    raise Refused("a review comment of a closed train could not be resolved")
                entry=self.write(dead,resolved=True)
            return self.owes(key,entry,self.store.read()[1])
        except FAILURES as error:
            if isinstance(error,Conflict) or (isinstance(error,Refused) and "lost its owner" in str(error)):
                raise
            self.failed(binding,key,pr,train,dead,entry,error)
            return self.owes(key,entry,state) if entry.get("posted") else row

    def answer_of(self,binding,key,dead,state,head,original):
        """(head, line, settled, newer) of an approved turn of this Task's developer that answered the dead thread, or None. The line
        is the developer's own numbered answer, read as the closing path reads it. It is settled only where the closing path
        would have closed the real thread: the answering head is on the pull request (`head`), a reason is confirmed by a
        review of that head, and no reviewer wrote on the thread after the turn settled. Otherwise it is the first answer found,
        for the carried text; `newer` says a reviewer wrote after that answer, which then answers what was said before it only."""
        if self.storage is None:
            return None
        import json
        from .plans import read_plan
        from .review_threads import answer_case,confirmed_head,contains
        from .security_threads import developer_answers
        found=None
        for receipt in (state.get("stages") or {}).get(f"{key}/development",[]):
            action=(state.get("actions") or {}).get(receipt) or {}
            if (action.get("status")!="settled" or action.get("disposition")!="approved" or not action.get("head")
                    or action.get("answersOnly")):
                continue
            for digest in dict.fromkeys((action.get("gateEvidence"),action.get("threadEvidence"))):
                try:
                    threads=json.loads(read_plan(self.storage,digest)).get("threads") or [] if digest else []
                except (OSError,ValueError):
                    continue
                number=next((index for index,item in enumerate(threads,1) if item.get("thread")==dead),None)
                if number is None:
                    continue
                said=developer_answers(binding,action["inputHead"],action["head"]).get(number)
                case=answer_case(said)
                if case is None:
                    continue
                settled=action.get("settledAt")
                newer=(any(at>=settled for at in original["times"]) if settled is not None else bool(original["times"])) or original["more"]
                ready=(case=="corrected" or confirmed_head(state,key,action["head"])) and not newer
                if ready and contains(binding,action["head"],head):
                    return action["head"],said,True,False
                found=found or (action["head"],said,False,newer)
        return found

    def named(self,key,live,state):
        """The train rows of the correction this Task's developer works from (or is out on) that name a thread of a draft
        train that has left the open drafts and was not carried yet, so that a Task already sent after a dead comment gets it
        carried though no pass recorded it. Only the packets of the correction itself are read, never the history."""
        if self.storage is None:
            return []
        import json
        from .plans import read_plan
        task=(state.get("tasks") or {}).get(str(key)) or {}
        found,seen=[],set()
        digests=list(dict.fromkeys(name for name in (task.get("correction"),(task.get("gateCorrection") or {}).get("digest"),
                                                     task.get("threadRider")) if name))
        # What this answer is about: the packets the developer works from and the head the Task published.
        sig=[*digests,(task.get("publication") or {}).get("head")]
        for digest in digests:
            try:
                packet=json.loads(read_plan(self.storage,digest))
            except (OSError,ValueError):
                continue
            for row in packet.get("threads") or []:
                dead=row.get("thread")
                if (row.get("train") and (row["train"] or {}).get("pr") and dead and dead not in live and dead not in seen
                        and dead not in (state.get("deadTrainCarry") or {})
                        and (state.get("deadTrainClosed") or {}).get(str(row["train"]["pr"]),{}).get("state")!="merged"
                        and not self.known(state,dead,sig)):
                    seen.add(dead)
                    found.append((row,sig))
        return found

    def known(self,state,dead,sig):
        """Whether the train of this named thread was read already for this packet and head: a thread not resolved is read again
        after RECHECK seconds, one resolved, or on a train closed without merging that owes nothing, is not read again."""
        seen=(state.get("deadTrainSeen") or {}).get(dead) or {}
        return seen.get("sig")==sig and bool(seen.get("done") or self.clock()-seen.get("at",0)<RECHECK)

    def remember(self,dead,row,sig,pulls,pr=None):
        """Record what the pass just read of a named thread's train, so that the next passes do not read it again."""
        pull=pulls.get(row["train"]["pr"])
        if pull is None:
            return
        closed=pull.get("state")=="closed" and not pull.get("merged") and not pull.get("merged_at")
        carried=dead in (self.store.read()[1].get("deadTrainCarry") or {})
        if not closed:
            # A thread already resolved on a train that is open owes nothing and is never read again for this packet; one
            # that is not resolved (and not among the draft's open threads) is read again after RECHECK seconds.
            try:
                resolved=original_of(dead) is None
            except FAILURES:
                resolved=False
            self.put("deadTrainSeen",dead,sig=sig,at=self.clock(),done=resolved,pr=pr)
        elif not carried:
            self.put("deadTrainSeen",dead,sig=sig,at=self.clock(),done=True,pr=pr)

    def mark_answered(self,binding,pr,dead,posted):
        """Mark the carried general comment answered, so that no train screen counts it again."""
        found=marked_general(binding,pr,dead)
        if found is not None and SETTLED not in found["body"]:
            query(["api","--method","PATCH",f'repos/{binding["slug"]}/issues/comments/{found["id"]}',
                   "-f","body="+found["body"]+"\n"+SETTLED])

    def repoint(self,key,dead,owed,original):
        """A Task already sent after the dead comment is corrected on the carried one: its correction packet names the carried
        thread, with the same number, and the dead one is no longer asked of it. Left alone while a developer is out."""
        if self.storage is None:
            return
        import json
        from .authority import canonical
        from .plans import read_plan,save_bytes
        for _ in range(8):
            tip,live=self.store.read()
            check_epoch(live,self.snapshot["epoch"])
            task=live.get("tasks",{}).get(str(key))
            if not task or task.get("active"):
                return
            moved={}
            for digest in [task.get("correction"),(task.get("gateCorrection") or {}).get("digest"),task.get("threadRider"),
                           *task.get("gateFindings",[])]:
                if not digest or digest in moved:
                    continue
                try:
                    packet=json.loads(read_plan(self.storage,digest))
                except (OSError,ValueError):
                    continue
                if not any(row.get("thread")==dead for row in packet.get("threads",[])):
                    continue
                packet["threads"]=[carried_into(row,owed) if row.get("thread")==dead else row for row in packet["threads"]]
                moved[digest]=save_bytes(self.storage,canonical(packet))
            if not moved:
                return
            for field in ("correction","threadRider"):
                task[field]=moved.get(task.get(field),task.get(field))
            if task.get("gateCorrection"):
                task["gateCorrection"]=dict(task["gateCorrection"],digest=moved.get(task["gateCorrection"].get("digest"),
                                                                                    task["gateCorrection"].get("digest")))
            task["gateFindings"]=[moved.get(digest,digest) for digest in task.get("gateFindings",[])]
            try:
                self.store.append(tip,live)
                return
            except Conflict:
                continue

    def settle(self,binding,key,pr,head,prior,live):
        """The rows a member's record holds in place of its train rows that left the open drafts: the carried row for each
        comment of a closed-unmerged train, the old row for one not carried yet. A row of a train that merged, or is open, is
        not this step's to carry and is left out as it always was; a general comment already carried stays owed until answered."""
        rows,pulls=[],{}
        state=self.store.read()[1]
        vanished=[row for row in prior if not row.get("general") and (row.get("train") or {}).get("pr") and row["thread"] not in live]
        rows+=[row for row in prior if row.get("general") and not self.answered(key,row,state)]
        # What an earlier pass posted for this pull request and has not finished answering on the dead thread goes on.
        unfinished=[dict(entry["posted"],thread=dead,train=dict(pr=entry["train"])) for dead,entry in
                    sorted((state.get("deadTrainCarry") or {}).items())
                    if entry.get("pr")==pr and entry.get("posted") and not (entry.get("replied") and entry.get("resolved"))
                    and dead not in {row["thread"] for row in vanished}]
        named=[(row,sig) for row,sig in self.named(key,live,state) if row["thread"] not in {r["thread"] for r in vanished}]
        signed={row["thread"]:sig for row,sig in named}
        for row in vanished+unfinished+[row for row,_ in named]:
            owed=self.one(binding,key,pr,head,row,pulls,state)
            if owed:
                rows.append(owed)
            if row["thread"] in signed and not owed:
                self.remember(row["thread"],row,signed[row["thread"]],pulls,pr)
            state=self.store.read()[1]
        seen=set()
        return [row for row in rows if not (row["thread"] in seen or seen.add(row["thread"]))]
