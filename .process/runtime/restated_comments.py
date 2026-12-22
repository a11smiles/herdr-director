"""A review comment that restates a point this Task already answered with a reason, on lines that have not changed since,
is answered by the process with that reason and resolved: no developer, Governor or recheck turn is spent on it.

A reviewer (the repository's code reviewer, or the process's own security review) that comments again on the same line of
the same file after the Task answered the point 'not an issue' or 'handled elsewhere', without the code under it having
changed, gets the same answer again. That is decided by three facts and never by how alike two texts are: the comment is on
the same path as an answered comment (comment_rounds.answered_before) on the line that comment's has become (the answered line
is followed from the head it was measured on to the head now, through the patch of the compare, and must not be touched), the
author GitHub reports is the same, and the opening words are the same. Only a comment on the right side of the diff that is not
outdated is ever taken. A comment that fails any of the three, or whose text says it has
new evidence, goes to the developer as it always did."""
import re
import subprocess
import sys

from .dispatch import Refused

FAILURES=(Refused,OSError,ValueError,KeyError,TypeError,AttributeError,RuntimeError,subprocess.SubprocessError)
NEW=re.compile(r"\bnew evidence\b",re.I)
HUNK=re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
ANSWERS=("Governor ruling:",)


def reasoned(answer):
    from .review_threads import answer_case
    text=str(answer or "")
    return answer_case(text)=="reasoned" or text.startswith(ANSWERS)


def carried(patch,line):
    """The line number at the newer commit of the line `line` at the older one, given one file's patch between them; None
    when a hunk changes or deletes that line, or the patch is not there."""
    if not isinstance(patch,str) or not isinstance(line,int) or line<1:
        return None
    rows=patch.split("\n")
    shift,index=0,0
    while index<len(rows):
        found=HUNK.match(rows[index])
        index+=1
        if not found:
            continue
        old_at,old_n,new_at,new_n=int(found[1]),int(found[2] or 1) if found[2]!="0" else 0,int(found[3]),int(found[4] or 1) if found[4]!="0" else 0
        body=[]
        while index<len(rows) and not rows[index].startswith("@@"):
            body.append(rows[index])
            index+=1
        while body and body[-1]=="":
            body.pop()
        if old_n==0:
            if old_at<line:
                shift+=new_n
                continue
            break
        if old_at+old_n-1<line:
            shift+=new_n-old_n
            continue
        if old_at>line:
            break
        old_no,new_no=old_at,new_at
        for text in body:
            kind=text[:1] or " "
            if kind=="\\":
                continue
            if kind=="+":
                new_no+=1
                continue
            if old_no==line:
                return new_no if kind==" " else None
            old_no+=1
            new_no+=1 if kind==" " else 0
        return None
    return line+shift


def moved_line(binding,older,newer,path,line,*,read=None,cache=None):
    """The line number at `newer` of `path` line `line` at `older`, from the commit range between them (full commit ids);
    None when it was changed or anything about it cannot be established: a range that is not a straight line of commits,
    a long list of files, a file renamed, or a patch GitHub did not give."""
    if older==newer:
        return line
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
        return None
    for entry in files:
        if not isinstance(entry,dict):
            return None
        if path in (entry.get("filename"),entry.get("previous_filename")):
            return carried(entry.get("patch"),line) if entry.get("status")=="modified" and entry.get("filename")==path else None
    return line


def same_reviewer(row,earlier):
    """Whether the author GitHub reports for this comment is the author of the answered one. Text never says who wrote it."""
    names=[str(name or "").removesuffix("[bot]") for name in (row.get("author"),earlier.get("author"))]
    return names[0]!="" and names[0]==names[1]


def same_words(row,earlier):
    """Whether this comment's opening text is the answered one's, spacing and case ignored (train_answers.digest)."""
    from .train_answers import digest
    return digest(row.get("body")) is not None and digest(row.get("body"))==digest(earlier.get("comment"),kept=True)


def match(binding,row,before,*,read=None,cache=None):
    """The newest earlier answer this comment restates, or None. The comment is on the right side of the diff, not outdated,
    by the same author, with the same words, on the same path and on the line that the answered one's has become."""
    if (not isinstance(row.get("line"),int) or not row.get("path") or row.get("train") or row.get("side")!="RIGHT"
            or row.get("outdated") is not False or NEW.search(str(row.get("body") or ""))):
        return None
    for earlier in reversed(before):
        if (earlier.get("path")!=row["path"] or not isinstance(earlier.get("line"),int) or earlier.get("side")=="LEFT"
                or not earlier.get("measured") or earlier.get("thread")==row["thread"] or not reasoned(earlier.get("answer"))
                or not same_reviewer(row,earlier) or not same_words(row,earlier)):
            continue
        if moved_line(binding,earlier["measured"],row["head"],row["path"],earlier["line"],read=read,cache=cache)==row["line"]:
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
