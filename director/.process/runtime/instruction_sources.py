"""Publish the effective registered project rules with verifiable sources for cold agent contexts."""
import hashlib
import json
import re
from fnmatch import fnmatchcase
from pathlib import Path
import subprocess

from .authority import canonical
from .dispatch import Refused
from .harness import launch_argv
from .settings import project_settings


def registered_rules(binding):
    project=binding["project"]
    root=Path(binding["root"])
    config=".process/project.json"
    digest=hashlib.sha256(canonical(project)).hexdigest()
    branch="refs/remotes/origin/"+binding["branch"]
    def git(*args):
        return subprocess.run(["git","--no-replace-objects","-C",root,*args],capture_output=True,timeout=15)
    revision=git("rev-parse","--verify",branch+"^{commit}")
    head=revision.stdout.decode().strip() if revision.returncode==0 else None
    ref=dict(path=config,sha256=digest)
    if head:
        blob=git("show",head+":"+config)
        if blob.returncode == 0:
            published = json.loads(blob.stdout)
            if project_settings(published) == project:
                ref["revision"] = head
                ref["sha256"] = hashlib.sha256(canonical(published)).hexdigest()
    sources=project.get("sources",{})
    rules={}
    def add(name,field,value):
        top=field.split(".")[0]
        rules[name]=dict(value=value,source=dict(ref,field=field))
        if top in sources:
            rules[name]["source"]["decision"]=sources[top]
    for name,field in (("protectedPaths","sandbox.writeProtected"),("testAdmission","testSuites"),
                       ("owners","owners"),("coaching","coaching")):
        current=project
        for part in field.split("."):
            current=current.get(part) if isinstance(current,dict) else None
        if current is not None:
            add(name,field,current)
    if "sessionCap" in project.get("director",{}).get("settings",{}):
        add("sessionCap","director.settings.sessionCap",project["director"]["settings"]["sessionCap"])
    docs={}
    if head:
        # Only published instruction files enter shared guidance. Local chat and drafts never do.
        paths = ["AGENTS.md",".claude/agents",".github/agents",".process/roles",".process/workflows",".process/definitions",".coaching"]
        if "coaching" in project:
            folder = project["coaching"]["folder"].rstrip("/")
            if not folder or folder!=Path(folder).as_posix() or folder=="." or Path(folder).is_absolute() or ".." in Path(folder).parts:
                raise Refused("coaching folder must be inside the project")
            if folder not in paths:
                paths.append(folder)
        output=git("--literal-pathspecs","ls-tree","-r","-z",head,"--",*paths)
        output.check_returncode()
        for line in output.stdout.split(b"\0"):
            if line:
                metadata,path=line.decode().split("\t",1)
                mode,kind,blob=metadata.split()
                if mode=="100644" and kind=="blob" and path.endswith(".md"):
                    docs[path]=blob
    return dict(config=ref,rules=rules,documentation=dict(revision=head,blobs=docs))


def grant_rules(cfg,stage):
    registered=cfg.get("instructionSources",{})
    rules=dict(registered.get("rules",{}))
    spec=cfg.get("director",{}) if stage=="director" else cfg.get("targets",{}).get(stage,{})
    if spec.get("harness"):
        harness=spec["harness"]
        role=spec.get("role",stage)
        args=launch_argv(harness,role,"Assigned work.",spec.get("model"))[:-1]
        source=Path(__file__).with_name("harness.py")
        rules["launch"]=dict(value=args,source=dict(path="runtime/harness.py",sha256=hashlib.sha256(source.read_bytes()).hexdigest()))
    if "sessionCap" not in rules:
        rules["sessionCap"]=dict(value=cfg.get("sessionCap",3),source=dict(path="runtime/registration.py",field="sessionCap"))
    review=cfg.get("targets",{}).get("plan",{})
    if review.get("harness"):
        rules["planReviewer"]=dict(value={k:review[k] for k in ("harness","model","role") if k in review},
                source=dict(path="runtime/registration.py",configuration=registered.get("config"),field="stageTargets.plan"))
    return dict(project=cfg["project"],stage=stage,rules=rules,documentation=registered.get("documentation",{}))


def write_grant(cfg,directory,stage):
    packet=grant_rules(cfg,stage)
    spec=cfg.get("director",{}) if stage=="director" else cfg.get("targets",{}).get(stage,{})
    role=spec.get("role",stage)
    docs=packet["documentation"]
    if isinstance(role,str) and re.fullmatch("[a-z][a-z0-9-]{0,63}",role):
        source=(".claude/agents/"+role+".md" if spec.get("harness")=="claude"
                else ".github/agents/"+role+".agent.md")
        supplements = [("projectRole","project-role.md",source)]
        coaching = packet["rules"].get("coaching",{}).get("value")
        if coaching:
            note = str(Path(coaching["folder"])/(role+".md"))
            if note != coaching["changelog"]:
                supplements.append(("projectCoaching","project-coaching.md",note))
        for key,filename,source in supplements:
            blobs = docs.get("blobs",{})
            blob = blobs.get(source)
            prefix,_,specialist = role.partition("-")
            if not blob and prefix in {"codex","claude","copilot"} and specialist in {"qa-analyst","reviewer"}:
                stem = Path(source).name
                if stem.startswith(role+"."):
                    source = str(Path(source).with_name(stem.removeprefix(prefix+"-")))
                    blob = blobs.get(source)
            if not blob:
                continue
            if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}",blob):
                raise Refused("invalid project role instruction identity")
            run=subprocess.run(["git","--no-replace-objects","-C",cfg["worktree"],"cat-file","blob",blob],
                               capture_output=True,timeout=15)
            if run.returncode:
                raise Refused("registered project role instructions are unavailable")
            role_file=directory/filename
            role_file.write_bytes(run.stdout)
            role_file.chmod(0o444)
            packet[key]={"source":source,"revision":docs["revision"],"blob":blob,"file":role_file.name}
    file=directory/"instructions.json"
    file.write_bytes(canonical(packet))
    file.chmod(0o444)


def protected_files(cfg):
    entries=cfg.get("instructionSources",{}).get("rules",{}).get("protectedPaths",{}).get("value",[])
    if not isinstance(entries,list) or any(not isinstance(p,str) or not p or ".." in Path(p).parts for p in entries):
        raise Refused("invalid registered protected paths")
    # Absolute host paths are outside the worker's filesystem.
    patterns=tuple(p.removeprefix("./") for p in entries if not p.startswith("/"))
    if any(not p or p=="." for p in patterns):
        raise Refused("invalid registered protected checkout path")
    return patterns


def protected_path(name,patterns):
    return any(fnmatchcase(str(parent),pattern) for parent in (Path(name),*Path(name).parents) for pattern in patterns)
