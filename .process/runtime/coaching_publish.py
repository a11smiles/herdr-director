"""Publish one independently reviewed coaching tree and recover an interrupted publication."""
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from datetime import datetime, timezone

from .coaching_changes import inspect_changes
from .config import project_binding
from .dispatch import Refused
from .journal import Conflict
from .plans import read_plan
from .pull_review import review_checkout
from .tracker import query
from .train_source import git


def prepare_publication(slot,job,writer,report,read):
    account = read(["api","user"])
    login = account.get("login","")
    if not re.fullmatch(r"[a-zA-Z0-9-]+(?:\[bot\])?",login) or type(account.get("id"))!=int or account["id"]<1:
        raise Refused("coaching publication requires the existing authenticated GitHub account")
    number = job["end"]
    actor = writer.get("target") or {}
    harness = {"copilot":"copilot-cli","claude":"claude-code","codex":"codex"}.get(actor.get("harness"))
    if not harness or not actor.get("role") or not writer.get("settledAt"):
        raise Refused("coaching publication requires the recorded writer assignment")
    attribution = dict(agent=dict(role=actor["role"],harness=harness,model=actor.get("model") or "unknown"),
                       recordedAt=datetime.fromtimestamp(writer["settledAt"],timezone.utc).isoformat())
    return dict(slot=slot,branch=f"performance-review-{number}",base=writer["inputHead"],tree=job["reviewedTree"],
                title=f"[performance review] Record coaching for window {number}",timestamp=writer["settledAt"],
                author=login,email=f'{account["id"]}+{login}@users.noreply.github.com',
                assessment=job["assessment"],qaAssessment=job["qaAssessment"],attribution=attribution,lane=job["lane"],
                body="Lane: %s\n\nReviewed %d recorded assignments. The independently reviewed changes cover:\n\n%s\n"
                     % (job["lane"],len(report["sources"]),"\n".join("- `"+p+"`" for p in report["delivery"]["files"])))


def open_project_review(source, head, intent, fence):
    root = Path(source["root"])
    name = source["project"]["scripts"]["openPr"]
    if not isinstance(name,str) or not name or Path(name).is_absolute() or ".." in Path(name).parts:
        raise Refused("invalid project review opener")
    opener = (root/name).resolve(strict=True)
    if not opener.is_relative_to(root):
        raise Refused("project review opener escaped its registered source")
    with tempfile.TemporaryDirectory() as directory:
        checkout = Path(directory)/"review"
        git(root,"worktree","add","-q","-b",intent["branch"],checkout,head)
        body = Path(directory)/"pr.md"
        body.write_text(intent["body"])
        fence()
        result = subprocess.run([opener,"--review",intent["title"],body],cwd=checkout,
                                env=dict(os.environ,PROCESS_PROJECT_ROOT=str(root)),
                                capture_output=True,stdin=subprocess.DEVNULL,timeout=180)
        if result.returncode:
            raise Refused("the registered project opener did not confirm the coaching PR")


def share_writer_note(root, head, intent, fence):
    ref = "refs/notes/agent"
    lines = {"added":0,"removed":0}
    parent = intent.get("previous",{}).get("head",intent["base"])
    for line in git(root,"diff","--numstat","--no-renames",parent,head).splitlines():
        added,removed,_ = line.split("\t",2)
        lines["added"] += int(added)
        lines["removed"] += int(removed)
    note = dict(intent["attribution"],schemaVersion=1,lines=lines,session={})
    if git(root,"ls-remote","--refs","origin",ref):
        git(root,"fetch","--no-tags","origin",ref+":"+ref)
    names = {row.split()[1] for row in git(root,"notes","--ref=agent","list").splitlines()}
    if head in names:
        if json.loads(git(root,"notes","--ref=agent","show",head))!=note:
            raise Refused("existing coaching attribution differs from the recorded writer")
        return
    git(root,"-c","user.name="+intent["author"],"-c","user.email="+intent["email"],
        "notes","--ref=agent","add","-m",json.dumps(note,sort_keys=True),head)
    fence()
    git(root,"push","origin",ref+":"+ref)
    observed = "refs/notes/verified-coaching"
    git(root,"fetch","--no-tags","origin",ref+":"+observed)
    if json.loads(git(root,"notes","--ref="+observed,"show",head))!=note:
        raise Refused("published coaching attribution differs from the recorded writer")


def publish_tree(binding,intent,report,policy,*,read=query,fence):
    if intent["base"]=="" or not re.fullmatch(r"performance-review-[1-9][0-9]*",intent["branch"]):
        raise Refused("invalid coaching publication identity")
    slug,branch = binding["slug"],intent["branch"]
    ref = "refs/heads/"+branch
    with review_checkout(binding) as source:
        root = source["root"]
        previous = intent.get("previous")
        parent = intent["base"]
        if previous:
            if previous["branch"]!=branch or previous["base"]!=parent:
                raise Refused("revised coaching does not belong to the original publication")
            parent = previous["head"]
            git(root,"fetch","--no-tags","origin",parent)
            if git(root,"rev-parse","FETCH_HEAD")!=parent:
                raise Refused("unable to recover the original published coaching commit")
        patch = report["delivery"]["patch"]
        checked = inspect_changes(root,intent["base"],patch,policy=policy)
        if checked["tree"]!=intent["tree"] or checked["lane"]!=intent["lane"]:
            raise Refused("coaching publication tree differs from the signed review")
        env = dict(os.environ,GIT_AUTHOR_NAME=intent["author"],GIT_AUTHOR_EMAIL=intent["email"],
                   GIT_COMMITTER_NAME=intent["author"],GIT_COMMITTER_EMAIL=intent["email"],
                   GIT_AUTHOR_DATE="@%s +0000"%intent["timestamp"],GIT_COMMITTER_DATE="@%s +0000"%intent["timestamp"])
        with tempfile.TemporaryDirectory() as tmp:
            env["GIT_INDEX_FILE"] = str(Path(tmp)/"index")
            def local(*args,data=None):
                result = subprocess.run(["git","--no-replace-objects","-c","core.hooksPath=/dev/null","-C",root,*args],
                                        input=data,env=env,capture_output=True,text=True,timeout=90)
                if result.returncode:
                    raise Refused("unable to reproduce reviewed coaching commit")
                return result.stdout.strip()
            local("read-tree",intent["base"])
            local("apply","--cached","--whitespace=nowarn","-",data=patch)
            tree = local("write-tree")
            if tree!=intent["tree"]:
                raise Refused("coaching commit differs from its verified tree")
            if previous and local("rev-parse",parent+"^{tree}")==tree:
                raise Refused("coaching correction must change the reviewed tree")
            head = local("commit-tree",tree,"-p",parent,"-m",intent["title"],"-m","Lane: "+intent["lane"])
        endpoint = f"repos/{slug}/pulls"
        def matched(*,allow_prior=False):
            rows = read(["api","--method","GET",endpoint,"-f","state=all","-f","head="+slug.split("/")[0]+":"+branch,
                         "-f","base="+binding["branch"]])
            if not isinstance(rows,list):
                raise Refused("invalid coaching PR readback")
            same = [row for row in rows if row.get("state")=="open" or row.get("merged_at")]
            allowed = {head}
            if previous and allow_prior and same and same[0].get("state")=="open":
                allowed.add(parent)
            if len(same)>1 or (same and (same[0]["head"]["sha"] not in allowed or
                    same[0]["head"]["repo"]["full_name"].casefold()!=slug.casefold() or same[0]["head"]["ref"]!=branch
                    or same[0]["base"]["ref"]!=binding["branch"] or same[0]["title"]!=intent["title"]
                    or same[0]["base"]["repo"]["full_name"].casefold()!=slug.casefold()
                    or not (same[0].get("body") or "").startswith(intent["body"].rstrip()))):
                raise Refused("coaching PR differs from the reviewed commit or destination")
            if previous and (not same or same[0]["number"]!=previous["pr"]):
                raise Refused("revised coaching requires its original PR")
            return same[0] if same else None
        existing = matched(allow_prior=True)
        if not existing or not existing.get("merged_at"):
            remote = git(root,"ls-remote","--refs","origin",ref)
            expected = head+"\t"+ref
            prior_ref = parent+"\t"+ref if previous else ""
            if remote not in {expected,prior_ref}:
                raise Refused("coaching branch belongs to a different commit")
            if remote!=expected:
                git(root,"merge-tree","--write-tree","HEAD",head)
                fence()
                git(root,"push","--force-with-lease="+ref+":"+(parent if previous else ""),"origin",head+":"+ref)
            if git(root,"ls-remote","--refs","origin",ref)!=expected:
                raise Refused("coaching branch readback differs from signed QA")
        share_writer_note(root,head,intent,fence)
        if previous:
            existing = matched()
        if existing is None:
            fence()
            if "openPr" in source["project"].get("scripts",{}):
                open_project_review(source,head,intent,fence)
            else:
                read(["api","--method","POST",endpoint,"-f","head="+branch,"-f","base="+binding["branch"],
                      "-f","title="+intent["title"],"-f","body="+intent["body"]])
            existing = matched()
        if existing is None or type(existing.get("number"))!=int or existing["number"]<1:
            raise Refused("coaching publication lacks a verified PR number")
        return dict(pr=existing["number"],head=head,base=intent["base"],branch=branch,tree=tree)


def publish_review(director,slot,enabled,*,read=query,publish=publish_tree):
    cfg,store=director.cfg,director.store
    archive = Path(cfg["witness"]).with_suffix(".coaching-evidence")
    for _ in range(8):
        tip,state = store.read()
        epoch,owner = state["epoch"],state["owner"]
        if owner["machine"]!=cfg["machine"] or state["project"]!=cfg["project"] or not enabled():
            return
        job = state["jobs"][slot]
        if job["state"]!="reviewed":
            return job.get("published")
        report = json.loads(read_plan(archive,job["assessment"]))
        packet = json.loads(read_plan(archive,job["evidence"]))
        if job.get("qaDisposition")!="approved":
            raise Refused("coaching publication requires independent approval")
        intent = job.get("publicationIntent")
        if not intent:
            job["publicationIntent"] = prepare_publication(slot,job,state["actions"][job["action"]],report,read)
            if job.get("published"):
                job["publicationIntent"]["previous"] = job["published"]
            try:
                store.append(tip,state)
            except Conflict:
                pass
            continue
        def fence():
            _,live = store.read()
            item=live["jobs"][slot]
            if (not enabled() or live["owner"]!=owner or live["epoch"]!=epoch or item["state"]!="reviewed"
                    or item.get("publicationIntent")!=intent):
                raise Refused("coaching publication lost its owner or signed review")
        fence()
        binding = project_binding(cfg["worktree"])
        if binding["slug"]!=cfg["project"]:
            raise Refused("coaching destination differs from its owner")
        result=publish(binding,intent,report,packet["delivery"],read=read,fence=fence)
        fence()
        job.update(state="checking-publication",published=result,publishedFiles=report["delivery"]["files"])
        try:
            store.append(tip,state)
            return result
        except Conflict:
            continue
    raise Conflict("coaching publication changed concurrently")
