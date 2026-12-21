"""Send a Task whose branch conflicts with the moved default branch back to development with the merge prepared.

A train that merges moves the default branch under every Task still in flight. When a Task's approved head no longer
merges with it, the process makes the merge commit itself, with the conflicts left marked, and the developer's next
turn starts on that commit and resolves them. The corrected head is reviewed again by the usual recheck rules."""
import fcntl
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from .authority import canonical
from .dispatch import Refused
from .plans import save_bytes
from .task_source import materialize_source
from .train_source import git


TREE=re.compile("[0-9a-f]{40}|[0-9a-f]{64}")
REF="refs/process/base-merge"
STAGES=("development","conformance","qa","completion")


def pending(task):
    """The prepared merge this Task's developer still has to resolve, or None."""
    merge=task.get("baseMerge") or {}
    gate=task.get("gateCorrection") or {}
    return merge if merge.get("digest") and gate.get("digest")==merge["digest"] and gate.get("head")==merge.get("head") else None


def pending_source(cfg,task,head):
    """Where the developer's merge turn starts: the prepared merge commit, in place of the Task's own head."""
    merge=pending(task)
    if not merge or task.get("stage")!="development" or merge["head"]!=head:
        return None
    repository=store(cfg)/(merge["merge"]+".git")
    if not repository.is_dir() or git(repository,"rev-parse","--verify",REF+"^{commit}")!=merge["merge"]:
        raise Refused("the prepared merge of the default branch is missing")
    return dict(repository=str(repository),revision=merge["merge"],verifiedHistory=True)


def turn_start(task,action,head):
    """The commit a turn of this Task starts on: the prepared merge for the development turn that resolves it, else the
    delivered head."""
    merge=pending(task)
    if merge and action.get("stage")=="development" and action.get("gateEvidence")==merge["digest"] and merge["head"]==head:
        return merge["merge"]
    from .base_refresh import record_for
    refreshed=record_for(task,head) if action.get("stage")=="development" else None
    if refreshed and refreshed["clean"]:
        # The process merged the default branch into this head: the turn starts on that merge. Reviews recorded on `head`
        # stay bound to it (they are matched by exact head); the merge is a different head.
        return refreshed["merge"]
    return head


def lead_step(task,issue,role):
    """What the lead is told while the merge is owed and no developer holds it, or None."""
    merge=pending(task)
    if not merge or task.get("stage")!="development" or task.get("active"):
        return None
    return dict(next="dispatch-role",issue=issue,role=role,approvedPlan=task.get("approvedPlan"),
                baseMerge=dict(base=merge["base"],files=merge["files"]),
                reason=f"base moved: merge the default branch at {merge['base']}. It moved while this task was in "
                       "review and the task branch no longer merges with it. Dispatch development now: the developer "
                       "starts on the merge the process prepared and resolves the conflicts in "
                       +", ".join(merge["files"])+". The corrected head is then reviewed again by conformance and QA "
                       "before its PR is published.")


def team_key(task,previous,key):
    """The lead assignment's identity: a new one when a merge of the default branch, or a conflict with another
    member of a train, reopens a Task its last lead already saw through to Ready. The later of the two decides."""
    merge,conflict=task.get("baseMerge"),task.get("trainConflict")
    if conflict and (task.get("gateCorrection") or {}).get("digest")==conflict["digest"] or conflict and not merge:
        merge=conflict
    if merge and previous.get("readyReceipt") and task.get("stage")!="complete":
        return hashlib.sha256(canonical([key,"base-merge",merge["digest"]])).hexdigest()
    return key


def store(cfg):
    root=Path(cfg["witness"]).with_suffix(".base-merges")
    root.mkdir(mode=0o700,parents=True,exist_ok=True)
    return root


def default_head(binding):
    """The default branch's head on the remote right now."""
    ref="refs/heads/"+binding["branch"]
    seen=git(binding["root"],"ls-remote","--refs","origin",ref)
    sha,_,name=seen.partition("\t")
    if name!=ref or not TREE.fullmatch(sha):
        raise Refused("the default branch head could not be read")
    return sha


def merged_tree(repository,head,base):
    """(the tree of merging base into head, the files left in conflict); no files means the merge is clean."""
    done=subprocess.run(["git","--no-replace-objects","-C",str(repository),"merge-tree","--write-tree","--name-only",
                         "--no-messages","-z",head,base],stdin=subprocess.DEVNULL,capture_output=True,timeout=300)
    parts=[os.fsdecode(part) for part in done.stdout.split(b"\0") if part]
    if done.returncode not in (0,1) or not parts or not TREE.fullmatch(parts[0]):
        raise Refused("the merge with the default branch could not be measured")
    return parts[0],sorted(set(parts[1:])) if done.returncode else []


def prepare(cfg,source,head,base,branch,trailer,*,cache=materialize_source):
    """Make the merge of `base` into the Task head `head`, conflicts left marked, in a repository of its own.

    Returns None when the two merge cleanly (nothing for a developer to do), else the merge commit and the files in
    conflict. The commit depends only on its two parents, so a repeated call returns the same one."""
    root=store(cfg)
    main=cache(cfg,dict(ref="refs/heads/"+branch,revision=base))
    with (root/"lock").open("a+b") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        with tempfile.TemporaryDirectory(dir=root) as private:
            repo=Path(private)/"merge.git"
            git(root,"init","--quiet","--bare","--template=","--object-format="+("sha1" if len(head)==40 else "sha256"),repo)
            git(repo,"fetch","--no-tags","--no-write-fetch-head","--update-shallow",
                Path(source["repository"]).resolve(strict=True).as_uri(),head)
            git(repo,"fetch","--no-tags","--no-write-fetch-head","--update-shallow",
                Path(main["repository"]).resolve(strict=True).as_uri(),base)
            if subprocess.run(["git","-C",str(repo),"merge-base","--is-ancestor",base,head],capture_output=True,
                              stdin=subprocess.DEVNULL,timeout=120).returncode==0:
                return None
            tree,files=merged_tree(repo,head,base)
            if not files:
                return None
            if git(repo,"ls-remote",Path(source["repository"]).resolve().as_uri(),"refs/notes/agent"):
                git(repo,"fetch","--no-tags","--no-write-fetch-head",Path(source["repository"]).resolve().as_uri(),
                    "refs/notes/agent:refs/notes/agent")
            when=git(repo,"show","-s","--format=%ct",base)+" +0000"
            message=(f"Merge {branch} at {base[:12]} into the task branch\n\n"
                     f"{branch} moved while this task was in review and the two no longer merge cleanly.\n"
                     "The conflicts are left marked in:\n"+"".join(f"- {name}\n" for name in files)+
                     "The next commit resolves them.\n\n"+trailer)
            env={k:v for k,v in os.environ.items() if not k.startswith("GIT_")}
            env.update(GIT_CONFIG_NOSYSTEM="1",GIT_CONFIG_GLOBAL=os.devnull,GIT_AUTHOR_NAME="Process",
                       GIT_AUTHOR_EMAIL="process@localhost",GIT_COMMITTER_NAME="Process",
                       GIT_COMMITTER_EMAIL="process@localhost",GIT_AUTHOR_DATE=when,GIT_COMMITTER_DATE=when)
            made=subprocess.run(["git","--no-replace-objects","-C",str(repo),"commit-tree",tree,"-p",head,"-p",base],
                                input=message.encode(),capture_output=True,env=env,timeout=120)
            merge=made.stdout.decode().strip()
            if made.returncode or not TREE.fullmatch(merge):
                raise Refused("the merge with the default branch could not be recorded")
            git(repo,"update-ref",REF,merge)
            final=root/(merge+".git")
            if not final.exists():
                shutil.move(str(repo),str(final))
            return dict(merge=merge,files=files)


def adopted_conflict(cfg,binding,issue,pr,head,lane=None,*,head_of=default_head,make=prepare,cache=materialize_source):
    """The prepared merge for an existing PR whose head no longer merges with the default branch, or None when it
    merges. The same merge commit a registered Task is given: conflicts left marked, in a repository of its own."""
    base=head_of(binding)
    source=cache(cfg,dict(ref=f"refs/pull/{pr}/head",revision=head))
    made=make(cfg,source,head,base,binding["branch"],trailer_for(issue,lane))
    return dict(made,head=head,base=base) if made else None


def adopted_source(cfg,merge):
    """Where the developer who resolves an existing PR's merge starts, and what the corrected head is compared with."""
    repository=store(cfg)/(merge["merge"]+".git")
    if not repository.is_dir() or git(repository,"rev-parse","--verify",REF+"^{commit}")!=merge["merge"]:
        raise Refused("the prepared merge of the default branch is missing")
    return dict(repository=str(repository),revision=merge["merge"],verifiedHistory=True)


def trailer_for(issue,lane):
    """The delivery lines every commit of a Task carries."""
    return f"Refs #{issue}\n"+(f"Lane: {lane}\n" if lane else "")


def route(cfg,binding,state,issue,storage,*,head_of=default_head,make=prepare,lane_of=None,source_of=None):
    """The journal changes that send this Task back to development to resolve its merge, or None when its head still
    merges with the default branch (or it has no delivered head to merge)."""
    task=state["tasks"][str(issue)]
    artifact=state["actions"].get(task.get("artifact")) or {}
    head=artifact.get("head")
    if not head or task.get("active") or task.get("gateCorrection") or task.get("correction"):
        return None
    if source_of is None:
        from .worker_receipts import source_for as source_of
    if lane_of is None:
        from .scope_intake import delivery_lane as lane_of
    base=head_of(binding)
    made=make(cfg,source_of(cfg,state,issue),head,base,binding["branch"],trailer_for(issue,lane_of(cfg,task)))
    if not made:
        return None
    packet=dict(gate="base-moved",issue=issue,head=head,base=base,branch=binding["branch"],merge=made["merge"],
                files=made["files"],
                instruction=(f"{binding['branch']} moved to {base} while this task was in review, and the task branch no "
                             "longer merges with it. Your checkout is the merge commit the process made, with the "
                             "conflicts left marked in the files listed. Resolve every conflict so the task's approved "
                             f"behaviour and {binding['branch']}'s changes both hold, remove every conflict marker, run "
                             "the project's checks, and commit the resolution as a new commit on top. Do not rebase, "
                             "amend or reset the merge commit, and change nothing else."))
    digest=save_bytes(storage,canonical(packet))
    if digest in task.get("resolved",[]):
        return None
    turns=dict(task.get("ownerTurns",{}))
    for stage in STAGES:
        # The default branch moving is not the Task's doing: its merge never spends the Task's own turns.
        turns[stage]=turns.get(stage,0)+1
    return dict(stage="development",correction=digest,gateCorrection=dict(head=head,digest=digest),ownerTurns=turns,
                baseMerge=dict(head=head,base=base,merge=made["merge"],files=made["files"],digest=digest),
                publicationError=None)


SHOWN=40000


def member_conflict(cfg,state,issue,storage,rejection,*,reference=None,show=None):
    """The journal changes that send a finished Task back to development because a train left its pull request out
    for a conflict with another member, or None when it has no delivered head or a correction is already under way.

    Its head still merges with the default branch, so there is no merge to prepare: the developer gets the files in
    conflict as the train holds them (the other member's change included) and changes the Task's own branch so both
    hold. This is the repair an adopted pull request gets for the same drop."""
    task=state["tasks"][str(issue)]
    artifact=state["actions"].get(task.get("artifact")) or {}
    head,drop=artifact.get("head"),rejection["drop"]
    if not head or head!=drop["head"] or task.get("active") or task.get("gateCorrection") or task.get("correction"):
        return None
    if reference is None:
        from .review_repair import conflict_reference
        reference=lambda:materialize_source(cfg,conflict_reference(Path(cfg["witness"]).with_suffix(".build-evidence"),rejection))
    if show is None:
        def show(source,name):
            found=subprocess.run(["git","--no-replace-objects","-C",source["repository"],"show",f"{source['revision']}:{name}"],
                                 capture_output=True,stdin=subprocess.DEVNULL,timeout=60)
            return found.stdout.decode(errors="replace") if found.returncode==0 else None
    train=reference()
    theirs={}
    for name in drop["files"]:
        text=show(train,name)
        theirs[name]=(None if text is None else text if len(text)<=SHOWN
                      else text[:SHOWN]+"\n[cut here: the file is longer than the process shows]")
    other=f"pull request #{drop['against_pr']}" if drop.get("against_pr") else "another pull request of the train"
    packet=dict(gate="train-conflict",issue=issue,pr=drop["pr"],head=head,train=rejection["train"],files=drop["files"],
                against=drop.get("against_pr"),theirs=theirs,
                instruction=(f"The train left this task's pull request out: it conflicts with {other}, which the train "
                             f"took first, in {', '.join(drop['files'])}. correction.json holds each of those files as "
                             "the train has it, with the other change in it (\"theirs\"; null where the train has no "
                             "such file). Change this task's own files so its approved behaviour and the other change "
                             "both hold and the two no longer conflict. Do not copy the other pull request's change "
                             "into this branch beyond what the conflict needs, run the project's checks, and commit "
                             "the repair as a new commit on top."))
    digest=save_bytes(storage,canonical(packet))
    if digest in task.get("resolved",[]):
        return None
    turns=dict(task.get("ownerTurns",{}))
    for stage in STAGES:
        # Another member's change is not the Task's doing: the repair never spends the Task's own turns.
        turns[stage]=turns.get(stage,0)+1
    return dict(stage="development",correction=digest,gateCorrection=dict(head=head,digest=digest),ownerTurns=turns,
                trainConflict=dict(head=head,digest=digest,pr=drop["pr"],against=drop.get("against_pr"),files=drop["files"]),
                publicationError=None)


def unresolved(repository,head,files):
    """The conflicted files that still hold a conflict marker at `head`."""
    left=[]
    for name in files:
        shown=subprocess.run(["git","--no-replace-objects","-C",str(repository),"show",f"{head}:{name}"],
                             capture_output=True,stdin=subprocess.DEVNULL,timeout=60)
        if shown.returncode==0 and re.search(rb"^(<<<<<<<|>>>>>>>) ",shown.stdout,re.MULTILINE):
            left.append(name)
    return left
