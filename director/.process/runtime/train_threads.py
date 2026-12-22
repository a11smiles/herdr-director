"""A draft train's open review threads are owed by its member Tasks until they are resolved, and hold its promotion.

From the hour a train is built until it is promoted, each pass reads the train's open review threads and gives each
to the member Task whose pull request changed the commented file. That Task then owes the comment exactly as it owes
a comment on its own pull request (review_threads): a correction on its branch, or a reason answered on the train's
thread. The thread is resolved on the train by the same closing path. A train with an open thread is not promoted
(promotion_record.promote_verified); nothing files a train comment in the backlog or resolves it unanswered."""
import re
import subprocess
import time

from .dispatch import Refused
from .seat_yield import fault
from .tracker import query


THREADS="""query($owner:String!,$repo:String!,$number:Int!,$after:String){repository(owner:$owner,name:$repo){
  pullRequest(number:$number){reviewThreads(first:50,after:$after){pageInfo{hasNextPage endCursor}
    nodes{id isResolved path line originalLine first:comments(first:1){nodes{fullDatabaseId url body author{login}}}
      last:comments(last:1){nodes{body author{login}}}}}}}}"""
FAILURES=(Refused,OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError)


def open_threads(binding,pr,*,read=query):
    """Every unresolved review thread of one pull request, with its first comment."""
    owner,repo=binding["slug"].split("/")
    args=["api","graphql","-f","query="+THREADS,"-f","owner="+owner,"-f","repo="+repo,"-F","number="+str(pr)]
    rows,cursor,cursors=[],None,set()
    while True:
        reply=read(args+(["-f","after="+cursor] if cursor else []))
        if reply.get("errors"):
            raise Refused("GitHub returned incomplete review threads")
        page=reply["data"]["repository"]["pullRequest"]["reviewThreads"]
        for node in page["nodes"]:
            first=(node["first"]["nodes"] or [None])[0]
            if node["isResolved"] or not first:
                continue
            last=(node["last"]["nodes"] or [first])[0]
            rows.append(dict(thread=node["id"],path=node["path"],
                             line=node["line"] if node["line"] is not None else node["originalLine"],
                             comment=first["fullDatabaseId"],url=first["url"],body=first["body"],
                             author=(first.get("author") or {}).get("login") or "a reviewer",
                             lastAuthor=(last.get("author") or {}).get("login"),lastBody=last["body"]))
        info=page["pageInfo"]
        if info["hasNextPage"] is not True:
            return rows
        cursor=info["endCursor"]
        if not isinstance(cursor,str) or not cursor or cursor in cursors:
            raise Refused("incomplete review thread pagination")
        cursors.add(cursor)


def changed_paths(binding,pr,*,read=query):
    pages=read(["api","--paginate","--slurp",f'repos/{binding["slug"]}/pulls/{pr}/files?per_page=100'])
    return {row["filename"] for page in pages for row in page}


def blocking(binding,train,rows,*,files=changed_paths):
    """The open threads that hold the train: those on a file the train still carries. A thread on a file only a member
    that left the train changed concerns code this train does not merge; its Task still owes the answer (it stays
    recorded and is resolved by the same closing path), and it holds no member that is still on the train. When the
    train's files cannot be read every thread holds it."""
    if not rows:
        return rows
    try:
        paths=files(binding,train)
    except FAILURES:
        return rows
    return [row for row in rows if row.get("path") is None or row["path"] in paths]


EVERY=300
FINDING=re.compile(r"\[R[1-3]\]")


def owning_member(binding,members,path,cache,*,files=changed_paths,others=(),fallback=True):
    """The pull request that changed the commented file: a member of the train first, then `others` (a pull request
    that left the train over this very comment still owns it); the train's first member when none did (a file only
    the train itself touches), so every comment has an owner; with `fallback` false, nobody when none did."""
    for row in [*members,*others]:
        if row["pr"] not in cache:
            try:
                cache[row["pr"]]=files(binding,row["pr"])
            except FAILURES:
                cache[row["pr"]]=set()
        if path in cache[row["pr"]]:
            return row
    return members[0] if members and fallback else None


def comment_digest(body):
    from .train_answers import digest
    return digest(body)


def assign(binding,train,members,*,read=query,files=changed_paths,others=(),fallback=True):
    """{member pull request: [the train's open threads it owes]}. A row carries the train's number, where the answer
    and the resolution are posted."""
    cache,found=dict(),dict()
    for row in open_threads(binding,train,read=read):
        member=owning_member(binding,members,row["path"],cache,files=lambda b,pr:files(b,pr,read=read),others=others,
                              fallback=fallback)
        if member is None:
            continue
        found.setdefault(member["pr"],[]).append(dict(
            thread=row["thread"],path=row["path"],line=row["line"],author=row["author"],url=row.get("url"),
            finding=bool(FINDING.search(row["body"] or "")),digest=comment_digest(row["body"]),train=dict(pr=train)))
    return found


def owed_on_trains(binding,candidates,*,read=query,files=changed_paths):
    """{pull request: [open threads of a draft train it owes]} for the pull requests among `candidates`, the Ready
    inventory. The owner of a thread is found among every pull request the train's body lists, a candidate or not (one
    that left the Ready inventory over this very comment still owns it), then the other candidates; a file none of them
    changed holds no candidate. A pull request that owes one is held out of the next train build; it rejoins when they
    are resolved."""
    from .train_cleanup import members,open_trains
    found={}
    for node in open_trains(binding,read=read):
        if not node["isDraft"]:
            continue
        listed=[dict(pr=pr) for pr in members(node.get("body"))]
        rest=[dict(pr=pr) for pr in sorted(candidates) if pr not in {row["pr"] for row in listed}]
        for pr,rows in assign(binding,node["number"],listed,read=read,files=files,others=rest,fallback=False).items():
            if pr in candidates:
                found.setdefault(pr,[]).extend(rows)
    return found


class DraftThreads:
    """The threads of every draft train, read at most once every EVERY seconds; the last good reading stands while a
    read fails, so a failed read never makes an owed comment disappear."""
    def __init__(self,*,clock=time.monotonic,read=query,out=None):
        self.clock,self.read,self.out,self.at,self.last,self.said=clock,read,out,None,{},None

    def refresh(self):
        """The next call reads the trains again, whatever the last reading's age."""
        self.at=None

    def __call__(self,binding,state):
        if self.at is not None and self.clock()-self.at<EVERY:
            return self.last
        self.at=self.clock()
        from .review_threads import owned
        from .train_cleanup import members,open_trains
        try:
            ours={pr:int(key) for key,pr in owned(state)}
            found={}
            for node in open_trains(binding,read=self.read):
                rows=[dict(issue=ours[pr],pr=pr) for pr in members(node.get("body")) if pr in ours]
                rest=[dict(issue=ours[pr],pr=pr) for pr in sorted(ours) if pr not in {row["pr"] for row in rows}]
                if node["isDraft"] and rows:
                    for pr,threads in assign(binding,node["number"],rows,read=self.read,others=rest).items():
                        found.setdefault(pr,[]).extend(threads)
            self.last=found
        except FAILURES as error:
            words=f"Draft train review threads not read: {fault(error)}: {str(error)[:200]}"
            if words!=self.said:
                self.said=words
                import sys
                print(words,file=self.out or sys.stderr,flush=True)
        return self.last
