"""A review comment on a draft train that was closed without merging holds no member Task.

The comment is about a combined diff that no longer exists, and nobody can answer it on a pull request that is closed.
Each such comment the member Task still owed is settled once, where it can be answered:
- its file and line are in the member's own change: a new review comment is made on the member's pull request, quoting the
  original, so it is the member's own thread (answered and resolved there by the usual path); then the dead thread is
  answered with where it went and resolved;
- they are not: the dead thread is answered with that reason and resolved, and nothing is owed.
A comment that cannot be settled now (a read or write failed) stays owed and is tried again; none is dropped silently."""
import re
import subprocess

from .dispatch import Refused
from .tracker import query

REPLY="""mutation($id:ID!,$body:String!){addPullRequestReviewThreadReply(input:{pullRequestReviewThreadId:$id,body:$body}){comment{id}}}"""
RESOLVE="""mutation($id:ID!){resolveReviewThread(input:{threadId:$id}){thread{id isResolved}}}"""
HUNK=re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@",re.M)
FAILURES=(Refused,OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError)
RAISED="Carried from review thread %s on draft train #%d, which was closed without merging (%s):\n\n%s"
RAISED_REPLY="This draft train was closed without merging. Its comment is raised on pull request #%d as its own thread, where it is answered and resolved."
ABSENT_REPLY="This draft train was closed without merging, and line %s of %s is not in the change of pull request #%d: nothing is owed for it."


def in_new_side(patch,line):
    """Whether `line` of the new file is inside a hunk of the patch; a file with no patch (too large to show) is taken as inside."""
    if not isinstance(patch,str) or not patch:
        return True
    for found in HUNK.finditer(patch):
        start=int(found.group(1))
        count=int(found.group(2)) if found.group(2) is not None else 1
        if start<=line<start+max(count,1):
            return True
    return False


def dead(binding,train,*,read=query):
    """Whether the train's pull request is closed and was not merged."""
    pull=read(["api",f'repos/{binding["slug"]}/pulls/{train}'])
    return pull.get("state")=="closed" and not pull.get("merged") and not pull.get("merged_at")


def member_files(binding,pr,*,read=query):
    pages=read(["api","--paginate","--slurp",f'repos/{binding["slug"]}/pulls/{pr}/files?per_page=100'])
    return {row["filename"]:row.get("patch") for page in pages for row in page}


def settle(binding,pr,head,rows,*,read=query):
    """(settled, kept, raised): the thread ids of `rows` (a member's recorded comments of closed trains) settled now, the rows
    that could not be (still owed), and whether a new thread was made on the member's pull request."""
    settled,kept,raised,files,own=[],[],False,None,None
    for row in rows:
        train=row["train"]["pr"]
        try:
            if not dead(binding,train,read=read):
                continue  # open, promoted or merged: not this step's to settle
            if files is None:
                files=member_files(binding,pr,read=read)
            path,line=row.get("path"),row.get("line")
            belongs=path in files and isinstance(line,int) and in_new_side(files[path],line)
            if belongs:
                from .train_threads import open_threads
                mark=RAISED%(row["thread"],train,row.get("url") or "no link",row.get("body") or "")
                own=open_threads(binding,pr,read=read) if own is None else own
                if not any(f"review thread {row['thread']} " in (t.get("body") or "") for t in own):
                    read(["api","--method","POST",f'repos/{binding["slug"]}/pulls/{pr}/comments',"-f","body="+mark,
                          "-f","commit_id="+head,"-f","path="+path,"-F","line="+str(line),"-f","side=RIGHT"])
                raised=True
            said=RAISED_REPLY%pr if belongs else ABSENT_REPLY%(line,path,pr)
            read(["api","graphql","-f","query="+REPLY,"-f","id="+row["thread"],"-f","body="+said])
            if read(["api","graphql","-f","query="+RESOLVE,"-f","id="+row["thread"]]).get("errors"):
                raise Refused("a review comment of a closed train could not be resolved")
            settled.append(row["thread"])
        except FAILURES:
            kept.append(row)
    return settled,kept,raised
