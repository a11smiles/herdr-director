"""A review comment that restates a point this Task already answered with a reason, on lines that have not changed since,
is answered by the process with that reason and resolved: no developer, Governor or recheck turn is spent on it.

A reviewer (the repository's code reviewer, or the process's own security review) that comments again on the same line of
the same file after the Task answered the point 'not an issue' or 'handled elsewhere', without the code under it having
changed, gets the same answer again. That is decided by three facts and never by how alike two texts are: the comment is on
the same path and line as an answered comment (comment_rounds.answered_before), the commit range from the head that was
answered to the head now changes none of that line (the patch of the compare, read hunk by hunk), and the comment is by the
same reviewer or is the process's own security finding. A comment that fails any of the three, or whose text says it has
new evidence, goes to the developer as it always did."""
import re
import subprocess
import sys

from .dispatch import Refused

FAILURES=(Refused,OSError,ValueError,KeyError,TypeError,AttributeError,RuntimeError,subprocess.SubprocessError)
FINDING=re.compile(r"\[R[1-3]\]")
NEW=re.compile(r"\bnew evidence\b",re.I)
HUNK=re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
ANSWERS=("Governor ruling:",)


def reasoned(answer):
    from .review_threads import answer_case
    text=str(answer or "")
    return answer_case(text)=="reasoned" or text.startswith(ANSWERS)


def unchanged(patch,line):
    """Whether the line `line` of the new side is the same line at the same number on the old side, given one file's patch."""
    if not isinstance(patch,str) or not isinstance(line,int) or line<1:
        return False
    rows=patch.split("\n")
    shift=0
    index=0
    while index<len(rows):
        found=HUNK.match(rows[index])
        index+=1
        if not found:
            continue
        old_at,old_n,new_at,new_n=int(found[1]),int(found[2] or 1),int(found[3]),int(found[4] or 1)
        body=[]
        while index<len(rows) and not rows[index].startswith("@@"):
            body.append(rows[index])
            index+=1
        if new_at>line and old_at>line:
            return shift==0
        if new_at+max(new_n,1)<=line and old_at+max(old_n,1)<=line:
            shift+=new_n-old_n
            continue
        old_no,new_no=old_at,new_at
        for text in body:
            if text.startswith("\\"):
                continue
            kind=text[:1]
            if kind==" " or text=="":
                if new_no==line:
                    return old_no==line and shift==0
                old_no+=1
                new_no+=1
            elif kind=="+":
                if new_no==line:
                    return False
                new_no+=1
            elif kind=="-":
                if old_no==line:
                    return False
                old_no+=1
        return False
    return shift==0


def same_lines(binding,older,newer,path,line,*,read=None,cache=None):
    """Whether `path` at `line` is the same at `newer` as at `older`, from the commit range between them. False when
    anything about it cannot be established: a range that is not a straight line of commits, a long list of files, a
    file renamed, or a patch GitHub did not give."""
    if older==newer:
        return True
    if read is None:
        from .tracker import query as read
    key=(older,newer)
    if cache is not None and key in cache:
        pulled=cache[key]
    else:
        pulled=read(["api",f'repos/{binding["slug"]}/compare/{older}...{newer}'])
        if cache is not None:
            cache[key]=pulled
    files=pulled.get("files") if isinstance(pulled,dict) else None
    if pulled.get("status") not in ("ahead","identical") or not isinstance(files,list) or len(files)>=300:
        return False
    for entry in files:
        if not isinstance(entry,dict):
            return False
        if path in (entry.get("filename"),entry.get("previous_filename")):
            return entry.get("status")=="modified" and entry.get("filename")==path and unchanged(entry.get("patch"),line)
    return True


def same_reviewer(row,earlier):
    """Whether this comment is by the reviewer that made the answered one, or is the process's own security finding."""
    if FINDING.search(str(row.get("body") or "")):
        return True
    names={str(name or "").removesuffix("[bot]") for name in (row.get("author"),earlier.get("author"))}
    return len(names)==1 and "" not in names


def match(binding,row,before,*,read=None,cache=None):
    """The newest earlier answer this comment restates, or None."""
    if (not isinstance(row.get("line"),int) or not row.get("path") or row.get("train") or NEW.search(str(row.get("body") or ""))):
        return None
    for earlier in reversed(before):
        if (earlier.get("path")!=row["path"] or earlier.get("line")!=row["line"] or not earlier.get("head")
                or earlier.get("thread")==row["thread"] or not reasoned(earlier.get("answer"))
                or not same_reviewer(row,earlier)):
            continue
        if same_lines(binding,earlier["head"],row["head"],row["path"],row["line"],read=read,cache=cache):
            return earlier
    return None


def restate(binding,issue,published,head,threads,before,*,close=None,read=None):
    """(the threads that stay, the threads answered) of a gate's open comments. A comment that restates an answered one
    gets that answer as its reply and is resolved, with one log line each."""
    if not threads or not before:
        return threads,[]
    if close is None:
        from .stop_rulings import close_comment as close
    kept,done,cache=[],[],{}
    for row in threads:
        try:
            earlier=match(binding,dict(row,head=head),before,read=read,cache=cache)
            if earlier:
                reply=(f"Handled elsewhere - this point was answered at {earlier['head']}, and {row['path']}:{row['line']} "
                       f"is unchanged since: {earlier['answer']} The comment gives no new evidence, so that answer stands "
                       "and the comment is resolved.")
                if close(binding,published.get("pr"),head,row["thread"],reply,body=reply):
                    done.append(row)
                    print(f"Task #{issue} review comment on {row['path']}:{row['line']} of PR #{published.get('pr')} restates a "
                          f"point answered at {earlier['head']} on unchanged lines: answered with that reason and resolved",
                          file=sys.stderr,flush=True)
                    continue
        except FAILURES as error:
            print(f"Task #{issue} restated review comment not answered by the process: {error}",file=sys.stderr,flush=True)
        kept.append(row)
    return kept,done
