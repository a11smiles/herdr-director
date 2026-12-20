"""Import the signed developer head into a broker-owned, private repository for subsequent stages."""
import os
import json
import hashlib
from pathlib import Path
import re
import stat
import subprocess
import tempfile

from .dispatch import Refused


def read_attribution(area,digest):
    if not isinstance(digest,str) or not re.fullmatch("[a-f0-9]{64}",digest):
        raise Refused("developer attribution requires a signed digest")
    fd = os.open(area/"outbox"/(digest+".notes"),os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as stream:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise Refused("developer attribution must be a regular file")
        raw = stream.read(131073)
    if len(raw)>131072 or hashlib.sha256(raw).hexdigest()!=digest:
        raise Refused("developer attribution differs from its signed receipt")
    notes = json.loads(raw)
    if not isinstance(notes,dict):
        raise Refused("developer attribution must identify its commits")
    return notes


def record_rounds(git,base,rounds):
    """Write the attribution note of every commit of the recorded developer turns that has none. A hosted worker's
    checkout runs the note hook only when the project carries one, and the process knows who made the turn: which
    role, on which harness and model. Only the branch's own commits are noted (first parent), never those a merge
    of the default branch brought in. A note the worker or an earlier turn wrote stands as it is."""
    import time
    noted=set()
    if git("for-each-ref","--format=%(objectname)","refs/notes/agent"):
        noted={line.split()[1] for line in git("notes","--ref=agent","list").splitlines() if len(line.split())==2}
    for turn in rounds:
        try:
            commits=git("rev-list","--first-parent",(turn.get("since") or base)+".."+turn["head"]).splitlines()
        except Refused:
            continue  # history this shallow copy does not hold: nothing of that turn is noted here
        for commit in commits:
            if commit in noted:
                continue
            added=removed=0
            for row in git("show","--numstat","--format=",commit).splitlines():
                parts=row.split("\t")
                if len(parts)>=3 and parts[0].isdigit() and parts[1].isdigit():
                    added,removed=added+int(parts[0]),removed+int(parts[1])
            at=time.strftime("%Y-%m-%dT%H:%M:%SZ",time.gmtime(int(git("show","-s","--format=%ct",commit))))
            value=json.dumps(dict(schemaVersion=1,agent=turn["agent"],session=turn["session"],
                                  lines=dict(added=added,removed=removed),recordedAt=at,recordedBy="process"),sort_keys=True)
            git("-c","user.name=Process","-c","user.email=process@localhost","notes","--ref=agent","add","-m",value,commit)
            noted.add(commit)


def import_head(area, source, head, *, scope,attribution=None,protected=(),beyond=None,rounds=()):
    """`beyond`, when given, collects the changed files outside `scope` instead of refusing them: the caller hands
    them to a reviewer for a ruling. `rounds` names the developer turns the process itself recorded (each with its
    `head`, the agent and the session of the turn, and `since` for a turn before this one): a commit of such a turn
    that carries no attribution note gets one from that record."""
    base = source["revision"]
    if not isinstance(head, str) or len(head) != len(base) or not re.fullmatch("[0-9a-f]{40}|[0-9a-f]{64}",head):
        raise Refused("invalid developer head")
    dest = area/("verified-"+head+".git")
    notes = read_attribution(area,attribution) if attribution is not None else {}
    git_env = {k:v for k,v in os.environ.items() if not k.startswith("GIT_")}
    git_env.update(GIT_CONFIG_NOSYSTEM="1",GIT_CONFIG_GLOBAL=os.devnull)
    def check_paths(repo):
        from .instruction_sources import protected_path
        changed=subprocess.check_output(["git","--no-replace-objects","-C",str(repo),"diff",
            "--no-ext-diff","--no-renames","--name-only","-z",base,head,"--"],env=git_env,timeout=120)
        files=[os.fsdecode(p) for p in changed.split(b"\0") if p]
        if source.get("main") and files:
            # The developer merged the default branch the process carried (refs/process/main): what arrived from it
            # unchanged is not the developer's change. Only a file that differs from main's own version is.
            git_env_main=subprocess.run(["git","--no-replace-objects","-C",str(repo),"diff","--no-ext-diff","--no-renames",
                "--name-only","-z",source["main"],head,"--"],env=git_env,capture_output=True,timeout=120)
            if git_env_main.returncode==0:
                own={os.fsdecode(p) for p in git_env_main.stdout.split(b"\0") if p}
                files=[name for name in files if name in own]
        if protected and any(protected_path(name,protected) for name in files):
            raise Refused("developer changes include a project-protected path")
        # A scope entry covers itself and, when it names a directory, everything inside it.
        outside=[name for name in files if name not in scope and not any(name.startswith(entry+"/") for entry in scope)]
        if outside and beyond is None:
            raise Refused("developer changes exceed the approved plan scope: "+", ".join(outside[:10]))
        if outside:
            beyond.extend(name for name in outside if name not in beyond)
    if dest.exists():
        marker = dest/"process-attribution"
        if (marker.read_text() if marker.exists() else None)!=attribution:
            raise Refused("developer artifact already has different attribution")
        check_paths(dest)
        return
    with tempfile.TemporaryDirectory(dir=area) as private:
        repo = Path(private)/"verified.git"
        def git(*args, stdin=None):
            result = subprocess.run(["git","--no-replace-objects","-c","core.hooksPath=/dev/null",*args],
                                    env=git_env,stdin=stdin,capture_output=True,text=True,timeout=120)
            if result.returncode:
                raise Refused("developer object verification failed")
            return result.stdout.strip()
        git("init","--template=","--bare","--object-format="+("sha1" if len(base)==40 else "sha256"),str(repo))
        git("-C",str(repo),"fetch","--update-shallow" if source.get("verifiedHistory") else "--depth=1","--no-tags",
            Path(source["repository"]).resolve(strict=True).as_uri(),base)
        fd = os.open(area/"outbox"/(head+".pack"), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd,"rb") as incoming, tempfile.TemporaryFile(dir=private) as pack:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise Refused("developer pack must be a regular file")
            # Copy once from a worker-writable mount. The verifier reads the private copy.
            while True:
                block = incoming.read(1024*1024)
                if not block:
                    break
                pack.write(block)
                if pack.tell() > 1024**3:
                    raise Refused("developer pack exceeds the worker storage limit")
            pack.seek(0)
            git("-C",str(repo),"index-pack","--stdin","--strict",stdin=pack)
        if git("-C",str(repo),"cat-file","-t",head) != "commit":
            raise Refused("developer head must name a commit")
        git("-C",str(repo),"merge-base","--is-ancestor",base,head)
        if source.get("main"):
            git("-C",str(repo),"fetch","--update-shallow","--no-tags",Path(source["repository"]).resolve(strict=True).as_uri(),source["main"])
        git("-C",str(repo),"update-ref","refs/heads/result",head)
        if source.get("verifiedHistory") and git("ls-remote",Path(source["repository"]).as_uri(),"refs/notes/agent"):
            git("-C",str(repo),"fetch","--no-tags",Path(source["repository"]).as_uri(),"refs/notes/agent:refs/notes/agent")
        commits = set(git("-C",str(repo),"rev-list",base+".."+head).splitlines())
        if notes.keys()-commits:
            raise Refused("developer attribution includes commits outside its assigned round")
        for commit,value in notes.items():
            if not isinstance(value,str) or len(value.encode())>16384:
                raise Refused("invalid developer commit note")
            entry = json.loads(value)
            if not isinstance(entry,dict) or entry.get("schemaVersion")!=1 or not all(isinstance(entry.get(k),dict) for k in ("agent","session","lines")):
                raise Refused("invalid attribution note format")
            git("-C",str(repo),"-c","user.name=Process","-c","user.email=process@localhost",
                "notes","--ref=agent","add","-m",value,commit)
        record_rounds(lambda *args:git("-C",str(repo),*args),base,rounds)
        if attribution is not None:
            (repo/"process-attribution").write_text(attribution)
        git("-C",str(repo),"fsck","--strict","--no-dangling",head)
        check_paths(repo)
        try:
            repo.rename(dest)
        except OSError:
            if not dest.is_dir():
                raise
