"""Measure a private coaching patch against the assigned commit in a disposable Git index."""
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import tempfile
from functools import lru_cache

from .dispatch import Refused
from .settings import project_settings


@lru_cache(maxsize=1)
def metadata_rules():
    return runpy.run_path(str(Path(__file__).resolve().parents[1]/"scripts/pr-metadata.py"))


def coaching_lane(config,paths):
    settings = metadata_rules()["settings_of"](config)
    if not settings.get("riskRules") or any("/skills/" in path for path in paths):
        return "High"
    floor,_,matched = metadata_rules()["risk_floor"](paths,settings)
    covered = {path for rule in matched for path in rule["files"]}
    return "Standard" if covered==set(paths) and floor in {"R0","R1"} else "High"


def inspect_changes(repository, head, patch, *, policy=None):
    if not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}",head) or not isinstance(patch,str) or not patch.strip():
        raise Refused("coaching changes require the assigned head and a unified diff")
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(PATH=os.environ["PATH"],HOME=tmp,GIT_CONFIG_GLOBAL=os.devnull,GIT_CONFIG_NOSYSTEM="1")
        clone = Path(tmp)/"review.git"
        def git(*args,data=None):
            result = subprocess.run(["git","--no-replace-objects","-c","core.hooksPath=/dev/null",*args],
                                    input=data,env=env,cwd=tmp,capture_output=True,timeout=120)
            if result.returncode:
                raise Refused("coaching patch does not apply to its assigned project head")
            return result.stdout
        git("clone","-q","--bare","--shared","--",str(Path(repository).resolve()),str(clone))
        env.update(GIT_DIR=str(clone),GIT_INDEX_FILE=str(Path(tmp)/"index"))
        git("read-tree",head)
        config = json.loads(git("show",head+":.process/project.json"))
        effective = project_settings(config)
        committed = effective.get("coaching",{})
        if policy is not None and policy!=committed:
            raise Refused("committed coaching rules differ from the assigned review policy")
        policy = committed
        if (type(policy.get("maxInstructionEdits"))!=int or policy["maxInstructionEdits"]<0
                or type(policy.get("maxActiveItems"))!=int or policy["maxActiveItems"]<1):
            raise Refused("project coaching edit limits are missing or invalid")
        folder = policy.get("folder","").rstrip("/")
        changelog = policy.get("changelog","")
        if (not folder or Path(folder).is_absolute() or folder=="." or folder!=Path(folder).as_posix()
                or ".." in Path(folder).parts or Path(changelog).parent!=Path(folder)):
            raise Refused("project has no usable coaching delivery scope")
        git("apply","--cached","--whitespace=nowarn","-",data=patch.encode())
        paths = sorted(p.decode() for p in git("diff","--cached","--no-renames","--name-only","-z",head).split(b"\0") if p)
        if changelog not in paths:
            raise Refused("record the coaching review in its project changelog")
        pairs = set()
        role_name = r"[a-z][a-z0-9-]*"
        for name in paths:
            record = git("ls-files","--stage","--",name).split()
            if len(record)<3 or record[0]!=b"100644" or record[2]!=b"0":
                raise Refused("coaching changes require regular Markdown documents")
            original = git("ls-tree",head,"--",name)
            if original and not original.startswith(b"100644 blob "):
                raise Refused("coaching change targets a non-document object")
            before = git("show",head+":"+name).decode() if original else ""
            after = git("show",":"+name).decode()
            if name == changelog or re.fullmatch(re.escape(folder)+r"/(?:archive|evidence)/"+role_name+r"\.md",name):
                removed = git("diff","--cached","--numstat","--no-renames",head,"--",name).split(b"\t",2)[1]
                if removed != b"0":
                    raise Refused("preserve earlier coaching history")
                continue
            if re.fullmatch(re.escape(folder)+"/"+role_name+r"\.md",name):
                if len(re.findall(r"(?m)^(?:\d+\.|[-*])\s+\S",after)) > policy["maxActiveItems"]:
                    raise Refused("coaching role exceeds the project's active item limit")
                continue
            role = re.fullmatch(r"\.(claude/agents/("+role_name+r")\.md|github/agents/("+role_name+r")\.agent\.md)",name)
            skill = re.fullmatch(r"\.(?:claude|github)/skills/("+role_name+r")/SKILL\.md",name)
            if not original or not (role or skill):
                raise Refused("change exceeds the coaching role's writing scope")
            # Agent tools and permissions live in YAML. Keep that published section byte-for-byte.
            if before.startswith("---\n"):
                end = before.find("\n---\n",4)
                if end<0 or not after.startswith(before[:end+5]):
                    raise Refused("coaching changes may not alter instruction permissions")
            elif after.startswith("---\n"):
                raise Refused("coaching changes may not introduce instruction permissions")
            if role:
                identifier = role[2] or role[3]
                pair = (f".claude/agents/{identifier}.md",f".github/agents/{identifier}.agent.md")
            else:
                identifier = skill[1]
                pair = tuple(f".{h}/skills/{identifier}/SKILL.md" for h in ("claude","github"))
            if identifier in {"performance-coach","team-performance-review"}:
                old = re.search(r"(?ms)^## Guardrails\s*\n.*?(?=^## |\Z)",before)
                new = re.search(r"(?ms)^## Guardrails\s*\n.*?(?=^## |\Z)",after)
                if old is None or new is None or old[0]!=new[0]:
                    raise Refused("changes to the coach's guardrails require owner review")
            if not set(pair).issubset(paths):
                raise Refused("coaching instruction changes require both harness mirrors")
            pairs.add(pair)
        if len(pairs)>policy["maxInstructionEdits"]:
            raise Refused("coaching changes exceed the project's instruction edit limit")
        if pairs:
            scripts = Path(__file__).resolve().parents[1] / "scripts"
            checker = runpy.run_path(str(scripts / "check_mirrors.py"))
            spec = checker["read_mirrors"](effective)
            substitutions = []
            if spec.substitutions:
                placeholders = dict(spec.placeholders)
                placeholders[checker["DERIVED"]] = checker["transcript_folder"](str(Path(repository).resolve()))
                if spec.substitutions == "@process":
                    substitutions = checker["load_substitutions"](str(scripts / "mirror-substitutions.json"), placeholders)
                else:
                    snapshot = Path(tmp)/"policy-source"
                    git("worktree","add","--quiet","--detach",str(snapshot),head)
                    substitutions = checker["load_substitutions"](spec.substitutions,placeholders,str(snapshot))
            for left,right in pairs:
                bodies = [checker["body"](git("show",":"+name).decode(),"front-matter") for name in (left,right)]
                if checker["normalize"](bodies[0],left,substitutions)!=checker["normalize"](bodies[1],left,substitutions):
                    raise Refused("coaching instruction mirrors contain different rules")
        return dict(files=paths,instructionEdits=len(pairs),coachingOnly=not pairs,
                    lane=coaching_lane(config,paths),tree=git("write-tree").decode().strip())
