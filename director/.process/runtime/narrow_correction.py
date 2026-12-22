"""A correction that changes only the lines its review comments pointed at keeps the reviews of the head it corrects.

A developer turn that answers review comments on a Task's pull request used to send every new head through
conformance and QA again, though the reviewers had approved the head the comments were made on and the new head differs
from it in the few lines the comments name. The process decides, from the commits themselves and never from anyone's
say-so, whether a correction is that narrow. When it is, conformance and QA are not run again: the head they approved
stays the approved one, the new head is recorded as a narrow correction of it (what changed, which comments), and the
security review, the hosted checks, the code reviewer, the completion check and the delivery gate all run on the new head.

The test, in full (`measure`). Everything is read from the correction's own commits, base..head, where base is the head the
developer was given (a process base refresh the Task was given is not part of the correction). A correction is narrow
only when ALL of these hold; the first that fails is the reason it takes the full review, exactly as before:
- the round's comments are one packet of unresolved review threads the process measured with their current line ranges
  (`mapped`), with no failing hosted check among them, and the correction has between 1 and COMMITS commits, none a merge;
- every changed file is modified (never added, deleted, renamed, copied, type- or mode-changed), is text, is not a lock,
  generated, vendored or pipeline file, and has a comment thread of the round on it;
- every changed hunk lies, on the old side, inside the thread's range widened by MARGIN lines on both sides. A thread's
  range is its start line to its line; an outdated thread (the host maps its line to no line of the head) covers nothing;
- a hunk in a test file only adds lines and removes none (a swapped assertion is the same length as the one it replaces);
- only threads of the repository's automated reviewer cover lines, on the right (new) side and not outdated; paths are
  read literally (no pathspec magic);
- the correction changes at most ROUND_LINES lines, the corrections stacked on one fully reviewed head are at most STACK,
  and together they change at most TOTAL_LINES lines.
MARGIN is 3: a comment names a line, and the fix for it reaches the statement around it, a guard or an import beside it,
not a different function. ROUND_LINES is 40 and TOTAL_LINES 100: a comment-sized change, well under what the reviewers' own
approvals took. STACK is 3 so that every fourth correction on a head is reviewed in full, and what the narrow ones change
together stays bounded. A correction that starts on the process's own refresh of the default branch is measured from that
merge, and the comment lines are taken to the merge only when the merge changed none of the files it corrects, so a base
refresh neither makes a narrow correction look wide nor hides a wide one.

The decision is recorded on the turn (`narrow`) and on the Task (`narrow`), sealed by a digest of its facts and bound to the
head the reviews approved and to the head accepted. `stands` is the one place that says a review of one head stands for
another, and only a recorded, sealed, still-valid correction makes it say so."""
import fnmatch
import hashlib
import json
import os
import re
import subprocess
import sys

MARGIN=3
ROUND_LINES=40
TOTAL_LINES=100
STACK=3
COMMITS=10
REVIEWED=("conformance","qa")
GENERATED=("*.lock","*-lock.json","*-lock.yaml","*.lockb","go.sum","*.min.js","*.min.css","*.map","*.pb.go","*_generated.*",
           "*.generated.*","*.snap","*.svg","*.pdf","*.png","*.jpg","*.gif")
PROTECTED=(".github/*",".process/*","*/node_modules/*","node_modules/*","*/vendor/*","vendor/*","*/dist/*","dist/*")
TESTS=re.compile(r"(^|/)(tests?|spec|__tests__|e2e)/|(^|/)test_[^/]*$|_test\.[^/]*$|\.(test|spec)\.[^/]*$")
HUNK=re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
SHA=re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


class NotNarrow(Exception):
    """The first reason a correction takes the full review."""


def canonical(value):
    return json.dumps(value,sort_keys=True,separators=(",",":"),ensure_ascii=True).encode()


def _git(repo,*args,ok=(0,)):
    env={k:v for k,v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1",GIT_CONFIG_GLOBAL=os.devnull)
    done=subprocess.run(["git","--no-replace-objects","--literal-pathspecs","-C",str(repo),*args],env=env,capture_output=True,timeout=60)
    if done.returncode not in ok:
        raise NotNarrow("the commits cannot be read here")
    return done.returncode,done.stdout


def trusted(row):
    """Whether a comment's author is a reviewer the process recognises for the comment round (the repository's automated
    reviewer, comment_rounds.AUTOMATED). A person's comment, a delivery review's finding under the owner's login and a
    comment whose author is unknown never widen the lines a correction may change: a commenter, the PR's own author
    included, could otherwise draw the range around any code with a multi-line comment."""
    from .comment_rounds import automated
    return automated(row)


def covers(packets,base):
    """{path: [(first, last, thread)]}: the line ranges, widened by MARGIN, of the round's current review threads. Raises
    NotNarrow for a packet that is not a plain measurement of comments."""
    found={}
    for packet in packets:
        if (not isinstance(packet,dict) or packet.get("gate")!="threads" or packet.get("checks") or not packet.get("mapped")
                or not isinstance(packet.get("threads"),list)):
            raise NotNarrow("the round is not only review comments with measured lines")
        for row in packet["threads"]:
            line,start=row.get("line"),row.get("start")
            if (not isinstance(row,dict) or row.get("train") or row.get("outdated") or row.get("left")
                    or not trusted(row) or type(line) is not int or line<1
                    or not isinstance(row.get("path"),str) or not row["path"]):
                continue
            first=start if type(start) is int and 1<=start<=line else line
            found.setdefault(row["path"],[]).append((max(1,first-MARGIN),line+MARGIN,str(row.get("thread") or "")))
    if not found:
        raise NotNarrow("no review comment of the round has a current line range")
    return found


def _changed(repo,base,head):
    """[(status, old mode, new mode, path)] of base..head with renames detected, or NotNarrow."""
    rows=[]
    parts=_git(repo,"diff","--raw","-z","-M","--no-ext-diff",base,head,"--")[1].split(b"\0")
    index=0
    while index<len(parts) and parts[index]:
        meta=parts[index].decode().lstrip(":").split()
        status=meta[4]
        paths=2 if status[0] in "RC" else 1
        names=[os.fsdecode(part) for part in parts[index+1:index+1+paths]]
        rows.append((status,meta[0],meta[1],names[-1]))
        index+=1+paths
    return rows


def _hunks(repo,base,head,path):
    out=_git(repo,"diff","-U0","--no-renames","--no-ext-diff",base,head,"--",path)[1].decode("utf-8","replace")
    rows=[]
    for line in out.splitlines():
        found=HUNK.match(line)
        if found:
            old,old_len=int(found.group(1)),int(found.group(2) if found.group(2) is not None else 1)
            new,new_len=int(found.group(3)),int(found.group(4) if found.group(4) is not None else 1)
            rows.append([old,old_len,new,new_len])
    return rows


def measure(repo,base,head,packets,*,git=_git):
    """The facts of a narrow correction, or raise NotNarrow(reason). `repo` holds base and head."""
    if not (isinstance(base,str) and isinstance(head,str) and SHA.fullmatch(base) and SHA.fullmatch(head)) or base==head:
        raise NotNarrow("the correction changed no head")
    cover=covers(packets,base)
    count=int(git(repo,"rev-list","--count",base+".."+head)[1].decode().strip() or 0)
    if not 1<=count<=COMMITS:
        raise NotNarrow(f"{count} commits")
    if git(repo,"rev-list","--merges",base+".."+head)[1].strip():
        raise NotNarrow("a merge commit in the correction")
    files=_changed(repo,base,head)
    if not files:
        raise NotNarrow("no change")
    total,hunks,used,seen=0,[],set(),set()
    stats={}
    for row in git(repo,"diff","--numstat","-z","--no-renames","--no-ext-diff",base,head,"--")[1].split(b"\0"):
        if row:
            added,removed,name=row.decode("utf-8","replace").split("\t",2)
            stats[name]=(added,removed)
    for status,old_mode,new_mode,path in files:
        if status!="M":
            raise NotNarrow({"A":"a file added","D":"a file deleted"}.get(status[0],"a file renamed or retyped")+": "+path)
        if old_mode!=new_mode or old_mode not in ("100644","100755"):
            raise NotNarrow("a file mode or type changed: "+path)
        if (any(fnmatch.fnmatchcase(path,glob) or fnmatch.fnmatchcase(os.path.basename(path),glob) for glob in GENERATED)
                or any(fnmatch.fnmatchcase(path,glob) for glob in PROTECTED)):
            raise NotNarrow("a lock, generated, vendored or pipeline file: "+path)
        if path not in cover:
            raise NotNarrow("a file no comment of the round is on: "+path)
        added,removed=stats.get(path,("-","-"))
        if not (added.isdigit() and removed.isdigit()):
            raise NotNarrow("a binary file: "+path)
        total+=int(added)+int(removed)
        for old,old_len,new,new_len in _hunks(repo,base,head,path):
            low,high=(old,old+old_len-1) if old_len else (old,old)
            near=[thread for first,last,thread in cover[path] if first<=low and high<=last]
            if not near:
                raise NotNarrow(f"a change at {path}:{old} outside every comment's lines")
            if TESTS.search(path) and not (old_len==0 and new_len>0):
                # An assertion swapped for a no-op has the same length: no change to what a test says or does is narrow,
                # only lines added beside it.
                raise NotNarrow("a test change that is not only added lines: "+path)
            used.update(near)
            hunks.append([path,old,old_len,new,new_len])
    if total>ROUND_LINES:
        raise NotNarrow(f"{total} changed lines, over {ROUND_LINES}")
    return dict(lines=total,files=sorted({row[0] for row in hunks}),hunks=hunks,threads=sorted(used))


def moved(repo,packets,base,files,*,git=_git):
    """NotNarrow unless the comments' lines still stand at `base`: the head the comments were measured on is `base`, or the
    process's own merge of the default branch left every file the correction changes as it was."""
    for packet in packets:
        measured=packet.get("head")
        if measured==base:
            continue
        if not isinstance(measured,str) or not SHA.fullmatch(measured):
            raise NotNarrow("the comments name no head")
        for path in files:
            if git(repo,"diff","--quiet",measured,base,"--",path,ok=(0,1))[0]:
                raise NotNarrow("the base refresh changed a file the comments are on: "+path)


def seal(entry):
    keys=("prior","start","head","lines","files","hunks","threads","action")
    return hashlib.sha256(canonical({key:entry.get(key) for key in keys})).hexdigest()


def _approved(state,issue,task,head):
    """Whether conformance and QA each hold an approving turn on `head` and its plan, with nothing disputed or unshown."""
    from .dispatch import review_receipts
    if (not head or task.get("disputedReview") or (task.get("disputeCase") or {}).get("state")=="pending"
            or task.get("unverifiedChecks") or task.get("metadataCorrection") or task.get("baseConflict")):
        return False
    for stage in REVIEWED:
        rows=[row for key,row in review_receipts(state,issue,stage) if key not in task.get("ownerReopened",())]
        if not any(row.get("disposition")=="approved" and row.get("inputHead")==head
                   and row.get("plan")==task.get("approvedPlan") and row.get("texts")==task.get("textDigest") for row in rows):
            return False
    return True


def valid(state,issue,task,head):
    """The Task's recorded narrow correction when it stands for `head`: its chain is sealed, runs from one fully reviewed
    head to `head`, and the reviews of that head are still approvals. None otherwise."""
    record=task.get("narrow")
    if not isinstance(record,dict) or record.get("head")!=head or not isinstance(record.get("entries"),list) or not record["entries"]:
        return None
    prior=record.get("base")
    lines=0
    for entry in record["entries"]:
        if (not isinstance(entry,dict) or entry.get("prior")!=prior or entry.get("digest")!=seal(entry)
                or not SHA.fullmatch(str(entry.get("head")))):
            return None
        prior=entry["head"]
        lines+=entry.get("lines") if type(entry.get("lines")) is int else TOTAL_LINES+1
    if (prior!=head or lines!=record.get("lines") or len(record["entries"])!=record.get("rounds") or record["rounds"]>STACK
            or lines>TOTAL_LINES or not _approved(state,issue,task,record["base"])):
        return None
    return record


def base_for(state,issue,task,head):
    """The fully reviewed head whose conformance and QA approvals stand for `head`, or None."""
    record=valid(state,issue,task,head) if task.get("narrow") else None
    return record["base"] if record else None


def stands(state,issue,task,approved,head):
    """Whether a review or QA report of `approved` is accepted for `head`: the same head, or a recorded narrow correction."""
    return approved==head or (bool(approved) and base_for(state,issue,task,head)==approved)


def reviewed_heads(state,issue,task,head):
    """The heads whose conformance and QA approvals count for `head`."""
    base=base_for(state,issue,task,head)
    return {head,base} if base else {head}


def starting(state,issue,task,given):
    """(fully reviewed head, rounds already stacked on it, lines already changed) for a turn given head `given`, or None.
    `given` is the head the turn started on, or the process's refresh of one."""
    refreshed=task.get("baseRefreshed") or {}
    candidates=[given]+([refreshed["head"]] if refreshed.get("merge")==given and refreshed.get("head") else [])
    for candidate in candidates:
        record=valid(state,issue,task,candidate) if task.get("narrow") else None
        if record:
            return record["base"],record["rounds"],record["lines"]
        if _approved(state,issue,task,candidate):
            return candidate,0,0
    return None


def decide(state,issue,task,action,repo,packets,head=None,*,git=_git):
    """Measure a development turn's correction. Returns (record or None, the log line). The record is what the turn
    carries as `narrow`; None means the full review."""
    head,given=head or action.get("head"),action.get("inputHead")
    name=f"Task #{issue} correction {str(head)[:12]}"
    try:
        found=starting(state,issue,task,given)
        if not found:
            raise NotNarrow("no head with both conformance and QA approved")
        reviewed,rounds,spent=found
        if rounds>=STACK:
            raise NotNarrow(f"{rounds} narrow corrections already stand on {reviewed[:12]}")
        facts=measure(repo,given,head,packets,git=git)
        if spent+facts["lines"]>TOTAL_LINES:
            raise NotNarrow(f"{spent+facts['lines']} lines changed since {reviewed[:12]}, over {TOTAL_LINES}")
        moved(repo,packets,given,facts["files"],git=git)
    except (NotNarrow,OSError,ValueError,KeyError,TypeError,IndexError,subprocess.SubprocessError) as error:
        reason=str(error) if isinstance(error,NotNarrow) else "the correction could not be measured"
        return None,f"{name}: not narrow ({reason}): full review"
    entry=dict(prior=task["narrow"]["head"] if rounds else reviewed,start=given,head=head,lines=facts["lines"],
               files=facts["files"],hunks=facts["hunks"],threads=facts["threads"],action=action.get("id"))
    entry["digest"]=seal(entry)
    entry["base"]=reviewed
    return entry,(f"{name}: narrow ({facts['lines']} lines in {len(facts['threads'])} threads' ranges): "
                  f"conformance and QA of {reviewed[:12]} stand")


def accept(state,issue,task,action):
    """The Task's new narrow record when `action` (an approved development turn) carries a sealed narrow correction that
    still holds, else None. Pure: it reads only the journal."""
    entry=action.get("narrow")
    if (not isinstance(entry,dict) or action.get("stage")!="development" or action.get("disposition")!="approved"
            or entry.get("head")!=action.get("head") or entry.get("start")!=action.get("inputHead")
            or entry.get("action")!=action.get("id") or entry.get("digest")!=seal(entry)
            or not action.get("gateEvidence") or action.get("repairPr") or task.get("metadataCorrection")):
        return None
    found=starting(state,issue,task,entry["start"])
    if not found or found[0]!=entry.get("base") or found[1]>=STACK or found[2]+entry.get("lines",TOTAL_LINES+1)>TOTAL_LINES:
        return None
    stored={key:entry[key] for key in entry if key!="base"}
    chain=list((task.get("narrow") or {}).get("entries",[])) if found[1] else []
    if found[1] and (chain[-1:] and chain[-1].get("head")!=stored["prior"]):
        return None
    return dict(base=found[0],head=entry["head"],rounds=found[1]+1,lines=found[2]+entry["lines"],entries=[*chain,stored])


def say(line,out=None):
    print(line,file=out or sys.stderr,flush=True)


def limitation(record):
    """The sentence a pull request's block carries for a head that conformance and QA did not review."""
    return (f"Conformance and QA reviewed {record['base'][:12]}, not this head: {record['head'][:12]} was accepted as a narrow "
            f"correction of it ({record['rounds']} correction{'' if record['rounds']==1 else 's'}, {record['lines']} changed "
            f"lines, each hunk within {MARGIN} lines of a review comment; record {record['entries'][-1]['digest'][:12]}). "
            "Hosted checks, the code reviewer and the security review ran on this head.")


def measuring(state,issue,head,measure):
    """`measure` (pull_review.review_packet or one shaped like it) bound to the head whose QA rows stand for `head`: the
    gate script and the metadata validator accept the approved head's rows for it, and only when the Task carries a valid
    sealed record. Any other head, a forged or stale record: `measure` itself, exactly as before."""
    task=(state.get("tasks") or {}).get(str(issue)) or {}
    base=base_for(state,issue,task,head) if task.get("narrow") else None
    if not base:
        return measure
    import functools
    return functools.partial(measure,approved=base)
