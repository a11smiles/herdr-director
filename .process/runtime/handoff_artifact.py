"""Transfer a verified developer commit and its attribution without transferring worker credentials."""
import os
from pathlib import Path
import re
import subprocess
import tempfile

from .dispatch import Refused
from .train_source import git
from .worker_receipts import action_area
from .task_source import materialize_source


def pack_command(repository, args, *, stdin, stdout):
    env={key:value for key,value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1",GIT_CONFIG_GLOBAL=os.devnull)
    command=["git","--no-replace-objects","-c","core.hooksPath=/dev/null","-C",repository,*args]
    run=subprocess.run(command,stdin=stdin,stdout=stdout,stderr=subprocess.PIPE,env=env,timeout=600)
    if run.returncode:
        raise Refused("handoff Git object verification failed")


def write_pack(repo, pack, tips):
    with tempfile.TemporaryFile() as refs, pack.open("xb") as output:
        refs.write(("\n".join(tips)+"\n").encode())
        refs.seek(0)
        pack_command(repo,["pack-objects","--stdout","--revs"],stdin=refs,stdout=output)


def shallow_commits(repo):
    shallow=repo/"shallow"
    return shallow.read_text().splitlines() if shallow.exists() else []


def initialize_pack(repo, head, shallow, pack):
    git(repo.parent,"init","--quiet","--bare","--template=",
        "--object-format="+("sha1" if len(head)==40 else "sha256"),repo)
    if shallow:
        if any(not re.fullmatch("[a-f0-9]{%d}" % len(head),oid) for oid in shallow):
            raise Refused("invalid shallow boundary in handoff")
        (repo/"shallow").write_text("\n".join(shallow)+"\n")
    with pack.open("rb") as source:
        pack_command(repo,["index-pack","--strict","--stdin"],stdin=source,stdout=subprocess.DEVNULL)


def export_source(cfg,source,pack):
    materialized=materialize_source(cfg,source)
    repo=Path(materialized["repository"])
    head=materialized["revision"]
    write_pack(repo,pack,[head])
    return dict(revision=head,shallow=shallow_commits(repo))


def restore_source(cfg,source,meta,pack):
    head=source["revision"]
    if meta["revision"]!=head:
        raise Refused("handoff source differs from the registered task revision")
    root=Path(cfg["witness"]).with_suffix(".source-cache")
    root.mkdir(mode=0o700,parents=True,exist_ok=True)
    target=root/(head+".git")
    ref="refs/process/task-sources/"+head
    if target.exists():
        if target.is_symlink() or git(target,"rev-parse",ref+"^{commit}")!=head:
            raise Refused("conflicting restored task source")
        return
    with tempfile.TemporaryDirectory(dir=root) as scratch:
        repo=Path(scratch)/"source.git"
        initialize_pack(repo,head,meta["shallow"],pack)
        git(repo,"update-ref",ref,head)
        git(repo,"fsck","--strict","--no-dangling",head)
        os.rename(repo,target)


def verify_metadata(meta):
    head=meta["head"]
    if not isinstance(head,str) or not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}",head):
        raise Refused("invalid handoff commit")
    for oid in [*meta["shallow"],*([meta["notes"]] if meta["notes"] else [])]:
        if not isinstance(oid,str) or not re.fullmatch("[a-f0-9]{%d}" % len(head),oid):
            raise Refused("invalid handoff Git boundary")
    if meta["attribution"] is not None and not re.fullmatch("[a-f0-9]{64}",meta["attribution"]):
        raise Refused("invalid handoff attribution")
    if not re.fullmatch("[a-f0-9]{64}",meta["action"]):
        raise Refused("invalid handoff action")


def export_artifact(cfg, action, pack):
    head=action["head"]
    repo=action_area(cfg,action["id"])/("verified-"+head+".git")
    if repo.is_symlink() or git(repo,"rev-parse","--verify","refs/heads/result^{commit}")!=head:
        raise Refused("handoff artifact differs from the approved developer head")
    marker=repo/"process-attribution"
    if (marker.read_text() if marker.is_file() else None)!=action.get("attribution"):
        raise Refused("handoff artifact attribution differs from the signed receipt")
    notes=git(repo,"for-each-ref","--format=%(objectname)","refs/notes/agent") or None
    meta=dict(head=head,action=action["id"],attribution=action.get("attribution"),notes=notes,
              shallow=shallow_commits(repo))
    verify_metadata(meta)
    write_pack(repo,pack,[x for x in (head,notes) if x])
    return meta


def restore_artifact(cfg, action, meta, pack):
    verify_metadata(meta)
    if (meta["action"],meta["head"],meta["attribution"])!=(action["id"],action["head"],action.get("attribution")):
        raise Refused("handoff metadata differs from the signed developer receipt")
    directory=action_area(cfg,action["id"])
    directory.mkdir(mode=0o700,parents=True,exist_ok=True)
    if directory.is_symlink():
        raise Refused("invalid handoff artifact directory")
    target=directory/("verified-"+meta["head"]+".git")
    def check(repo):
        if (repo.is_symlink() or git(repo,"rev-parse","refs/heads/result^{commit}")!=meta["head"] or
                (git(repo,"for-each-ref","--format=%(objectname)","refs/notes/agent") or None)!=meta["notes"]):
            raise Refused("restored developer heads differ")
        marker=repo/"process-attribution"
        if (marker.read_text() if marker.exists() else None)!=meta["attribution"]:
            raise Refused("restored developer attribution differs")
        git(repo,"fsck","--strict","--no-dangling",meta["head"],*([meta["notes"]] if meta["notes"] else []))
    if target.exists():
        check(target)
        return
    with tempfile.TemporaryDirectory(dir=directory) as temporary:
        repo=Path(temporary)/"result.git"
        initialize_pack(repo,meta["head"],meta["shallow"],pack)
        git(repo,"update-ref","refs/heads/result",meta["head"])
        if meta["notes"]:
            git(repo,"update-ref","refs/notes/agent",meta["notes"])
        if meta["attribution"]:
            (repo/"process-attribution").write_text(meta["attribution"])
        check(repo)
        os.rename(repo,target)
