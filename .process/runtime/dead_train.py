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
  names the file and the line."""
import re
import subprocess

from .dispatch import Refused
from .security_threads import RESOLVE
from .tracker import query

FAILURES=(Refused,OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError)
REPLY="""mutation($id:ID!,$body:String!){addPullRequestReviewThreadReply(input:{pullRequestReviewThreadId:$id,body:$body}){comment{id}}}"""
THREAD="""query($id:ID!){node(id:$id){... on PullRequestReviewThread{id isResolved
  first:comments(first:1){nodes{body diffHunk author{login}}} last:comments(last:1){nodes{body}}}}}"""
HUNK=re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
MARKER="<!-- carried-from:%s -->"
TRIVIAL=3


def is_dead(binding,train,*,read=query):
    """Whether the train's pull request is closed and was not merged."""
    pull=read(["api",f'repos/{binding["slug"]}/pulls/{train}'])
    return pull.get("state")=="closed" and not pull.get("merged") and not pull.get("merged_at")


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


def original_of(thread,*,read=query):
    """What the dead thread's first comment said: {body, hunk, author, last}, or None when the thread is resolved or gone."""
    node=((read(["api","graphql","-f","query="+THREAD,"-f","id="+thread]).get("data") or {}).get("node")) or {}
    first=((node.get("first") or {}).get("nodes") or [None])[0]
    if node.get("id")!=thread or node.get("isResolved") or not first:
        return None
    last=((node.get("last") or {}).get("nodes") or [first])[0]
    return dict(body=first["body"],hunk=first.get("diffHunk") or "",author=(first.get("author") or {}).get("login"),last=last["body"])


def member_files(binding,pr,*,read=query):
    pages=read(["api","--paginate","--slurp",f'repos/{binding["slug"]}/pulls/{pr}/files?per_page=100'])
    return {row["filename"]:row.get("patch") for page in pages for row in page}


def also_changed(binding,train_pull,pr,path,*,read=query):
    """The other members of the train whose change holds this file."""
    from .train_cleanup import members
    found=[]
    for other in members(train_pull.get("body")):
        if other!=pr and path in member_files(binding,other,read=read):
            found.append(other)
    return found


def text_of(train,row,original,placed,others):
    """What is posted on the member's pull request, with the hidden marker that makes the carrying happen once."""
    where=f"{row['path']}, line {row['line']}" if row.get("line") else row["path"]
    parts=[f"Carried from train #{train}, by {row['author']}: {original['body']}",""]
    if placed=="general":
        parts.append(f"This comment was made on {row['path']}, line {row.get('line')}, of draft train #{train}, which was closed "
                     f"without merging. {row['path']} is not in this pull request's change, so it is posted here.")
    else:
        parts.append(f"(Made on {where} of draft train #{train}, which was closed without merging.)")
    if others:
        parts.append(f"{row['path']} is also changed by pull request "+", ".join(f"#{number}" for number in others)+".")
    return "\n".join(parts)+"\n\n"+MARKER%row["thread"]


def carry(binding,pr,head,row,original,files,others,train,*,read=query):
    """Post one comment on the member's pull request. Returns the row the member's Task owes for it."""
    from .train_threads import open_threads
    slug,path=binding["slug"],row["path"]
    line=line_in(files[path],original.get("hunk")) if path in files and original.get("hunk") else None
    placed="general" if path not in files else "line" if line else "file"
    body=text_of(train,row,original,placed,others)
    if placed=="general":
        made=read(["api","--method","POST",f"repos/{slug}/issues/{pr}/comments","-f","body="+body])
        return dict(row,thread=row["thread"],url=made.get("html_url"),general=True,train=None)
    flags=["-F","line="+str(line),"-f","side=RIGHT"] if placed=="line" else ["-f","subject_type=file"]
    read(["api","--method","POST",f"repos/{slug}/pulls/{pr}/comments","-f","body="+body,"-f","commit_id="+head,
          "-f","path="+path,*flags])
    mine=[found for found in open_threads(binding,pr,read=read) if MARKER%row["thread"] in (found["body"] or "")]
    if not mine:
        raise Refused("a carried review comment was not found on its pull request")
    return dict(row,thread=mine[0]["thread"],line=line,url=mine[0]["url"],train=None)


def settle(binding,pr,head,prior,live,fence,*,read=query):
    """The rows a member's record holds in place of its train rows that left the open drafts: the carried row for each comment
    of a closed-unmerged train, the old row for one that could not be carried yet. A row of a train that merged, or is
    open, is not this step's to carry and is left out as it always was."""
    rows,files,pulls=[],None,{}
    for row in prior:
        if row.get("general"):
            rows.append(row)
            continue
        train=(row.get("train") or {}).get("pr")
        if not train or row["thread"] in live:
            continue
        try:
            if train not in pulls:
                pulls[train]=read(["api",f'repos/{binding["slug"]}/pulls/{train}'])
            pull=pulls[train]
            if not (pull.get("state")=="closed" and not pull.get("merged") and not pull.get("merged_at")):
                continue
            original=original_of(row["thread"],read=read)
            if original is None:
                continue
            files=member_files(binding,pr,read=read) if files is None else files
            others=also_changed(binding,pull,pr,row["path"],read=read) if row["path"] in files else []
            fence()
            made=carry(binding,pr,head,row,original,files,others,train,read=read)
            say=f"This draft train was closed without merging. Its comment is carried to {made.get('url')}, where it is answered."
            read(["api","graphql","-f","query="+REPLY,"-f","id="+row["thread"],"-f","body="+say])
            read(["api","graphql","-f","query="+RESOLVE,"-f","id="+row["thread"]])
            rows.append(made)
        except FAILURES:
            rows.append(row)
    return rows
