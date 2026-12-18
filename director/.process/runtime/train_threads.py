"""Carry a train's open review threads to the backlog so a comment never holds or rejects the train."""
import hashlib
from pathlib import Path
import subprocess

from .authority import canonical
from .dispatch import Refused
from .journal import Conflict
from .plans import save_bytes
from .security_threads import RESOLVE
from .tracker import query


THREADS="""query($owner:String!,$repo:String!,$number:Int!,$after:String){repository(owner:$owner,name:$repo){
  pullRequest(number:$number){reviewThreads(first:50,after:$after){pageInfo{hasNextPage endCursor}
    nodes{id isResolved path line originalLine first:comments(first:1){nodes{fullDatabaseId url body author{login}}}
      last:comments(last:1){nodes{body author{login}}}}}}}}"""
NOTE="Recorded as an incidental finding for the backlog, against #%d. It does not hold this train."
OUTCOME="The review comment is corrected in the code, or answered on its thread with the reason it does not apply."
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


def source_issue(binding,members,path,cache,*,files=changed_paths):
    """The Task whose member pull request changed the commented file; the train's first Task when none can be told."""
    tasks=[row for row in members if type(row.get("issue")) is int]
    for row in tasks:
        if row["pr"] not in cache:
            try:
                cache[row["pr"]]=files(binding,row["pr"])
            except FAILURES:
                cache[row["pr"]]=set()
        if path in cache[row["pr"]]:
            return row["issue"]
    return tasks[0]["issue"] if tasks else None


def record_thread(cfg,store,row,issue,train):
    """Enter one thread in the backlog-filing queue once; a thread already entered keeps its first record."""
    where=f'{row["path"]} line {row["line"]}' if row["line"] is not None else row["path"]
    observation=dict(title=f'Review comment on {row["path"]} in train #{train["pr"]}'[:200],
                     observed=(f'{row["author"]} commented on {where} of train pull request #{train["pr"]} '
                               f'({row["url"]}): {row["body"]}')[:8000],
                     outcome=OUTCOME)
    digest=save_bytes(Path(cfg["witness"]).with_suffix(".incidental-evidence"),canonical(observation))
    for _ in range(8):
        tip,state=store.read()
        if not state or (state.get("owner") or {}).get("machine")!=cfg["machine"]:
            raise Refused("review thread filing lost its project owner")
        findings=state.setdefault("incidentalFindings",{})
        if any(item.get("thread")==row["thread"] for item in findings.values()):
            return
        identity=hashlib.sha256(canonical([issue,digest])).hexdigest()
        if identity in findings:
            findings[identity].setdefault("thread",row["thread"])
        else:
            findings[identity]=dict(issue=issue,source="train-thread/"+row["thread"],thread=row["thread"],
                                    status="awaiting-architect",digest=digest)
        try:
            store.append(tip,state)
            return
        except Conflict:
            continue
    raise Conflict("review thread filing needs journal reconciliation")


def close_thread(binding,pr,row,issue,fence,*,read=query):
    """Say on the thread where the comment went, then resolve it. A thread that stays open is still carried."""
    note=NOTE % issue
    fence()
    if row["lastBody"]!=note:
        read(["api","--method","POST",f'repos/{binding["slug"]}/pulls/{pr}/comments/{row["comment"]}/replies',"-f","body="+note])
    read(["api","graphql","-f","query="+RESOLVE,"-f","id="+row["thread"]])


def carry_review_threads(cfg,store,binding,train,members,fence,*,read=query,files=changed_paths):
    """Record every open review thread of the train as an incidental finding, answer it and resolve it. Returns the
    thread ids the backlog now holds; the merge inspection treats those as handled whether or not they closed."""
    cache,carried={},[]
    for row in open_threads(binding,train["pr"],read=read):
        _,state=store.read()
        known=next((item for item in state.get("incidentalFindings",{}).values() if item.get("thread")==row["thread"]),None)
        issue=known["issue"] if known else source_issue(binding,members,row["path"],cache,files=lambda b,pr:files(b,pr,read=read))
        carried.append(row["thread"])
        if issue is None:
            # A train with no Task to file against still merges; the comment stays on the merged pull request.
            continue
        if not known:
            record_thread(cfg,store,row,issue,train)
        try:
            close_thread(binding,train["pr"],row,issue,fence,read=read)
        except FAILURES:
            continue
    return sorted(carried)
