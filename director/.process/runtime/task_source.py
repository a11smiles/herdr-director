"""Pin new work to the registered default branch and resume existing work at its measured revision."""
import fcntl
from pathlib import Path
import re

from .delivery import SHA
from .dispatch import Refused
from .migration import history_baseline
from .train_source import git


def validate_source(value):
    if not isinstance(value,dict) or set(value)!={"ref","revision"}:
        raise Refused("task source needs a ref and immutable revision")
    ref,revision = value["ref"],value["revision"]
    if (not isinstance(revision,str) or not SHA.fullmatch(revision) or not isinstance(ref,str)
            or not re.fullmatch(r"refs/(?:pull/[1-9][0-9]*/head|heads/[\w./-]+)",ref)):
        raise Refused("invalid task source identity")
    return dict(ref=ref,revision=revision)


def prepare_source(cfg,state,issue,binding):
    task = state["tasks"][str(issue)]
    previous = (task.get("launchAdmission") or {}).get("source")
    if previous:
        return previous
    registered = task.get("source")
    default = "refs/heads/"+binding["branch"]
    if registered:
        ref = registered["ref"]
        if ref!=default and not ref.startswith("refs/pull/"):
            raise Refused("migrated task needs its default branch or measured PR ref")
    else:
        if task["historyBaseline"]["evidence"]!=history_baseline({"newTask":True})["evidence"]:
            raise Refused("migrated work needs its verified starting revision")
        ref = default
    root = cfg["worktree"]
    actual = git(root,"ls-remote","--refs","--exit-code",cfg["remote"],ref).split("\t")
    if len(actual)!=2 or actual[1]!=ref:
        raise Refused("registered task source is unavailable")
    source = validate_source(dict(ref=ref,revision=actual[0]))
    if registered and registered!=source:
        raise Refused("task source moved since scope registration")
    if ref.startswith("refs/pull/"):
        from .pull_review import task_evidence
        task_evidence(binding,issue,int(ref.split("/")[2]),source["revision"])
    materialize_source(cfg,source)
    return source


def materialize_source(cfg,source):
    revision = validate_source(source)["revision"]
    root = Path(cfg["witness"]).with_suffix(".source-cache")
    root.mkdir(mode=0o700,parents=True,exist_ok=True)
    restored=root/(revision+".git")
    ref="refs/process/task-sources/"+revision
    if restored.exists():
        if restored.is_symlink() or git(restored,"rev-parse","--verify",ref+"^{commit}")!=revision:
            raise Refused("restored task source differs from the registered commit")
        return dict(repository=str(restored),revision=revision)
    repo = root/"commits.git"
    with (root/"lock").open("a+b") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        if not repo.exists():
            git(root,"init","--quiet","--bare","--template=",repo)
        if git(repo,"for-each-ref","--format=%(objectname)",ref)!=revision:
            git(repo,"-c","fetch.fsckObjects=true","fetch","--no-tags","--no-write-fetch-head","--",
                cfg["remote"],revision+":"+ref)
        if git(repo,"rev-parse","--verify",ref+"^{commit}")!=revision:
            raise Refused("task source cache differs from its signed revision")
    return dict(repository=str(repo),revision=revision)
