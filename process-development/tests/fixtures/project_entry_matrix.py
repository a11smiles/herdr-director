"""Exercise installed entry points without an owner session, GitHub credentials, or a live project."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading

source = Path(__file__).resolve().parents[2]
runtime = Path(sys.argv[1]).resolve()
payload = json.loads((source/"packaging/bundle-files.json").read_text())
cases = []


def snapshot(folder):
    return {str(p.relative_to(folder)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in folder.rglob("*") if p.is_file() and ".git" not in p.parts}


def install(folder):
    for name in payload:
        target = folder / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(runtime / name, target)
    (folder/"release-manifest.json").write_text(json.dumps({"files":payload}))


def call(args, cwd, env, expected=0):
    result = subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True, timeout=15)
    assert result.returncode == expected, (args, result.returncode, result.stderr, result.stdout)
    return result.stdout + result.stderr


fake_gh = '''#!/usr/bin/env python3
import json, os, subprocess, sys
from pathlib import Path
args = sys.argv[1:]
root = Path(subprocess.check_output(["git","rev-parse","--show-toplevel"],text=True).strip())
slug = "org/" + root.name
branch = "base-" + root.name
number = 4 if root.name == "alpha" else 5
status = root/"fixture-status"
def page(rows):
    return dict(nodes=rows,pageInfo=dict(hasNextPage=False,endCursor=None))
with (root / "calls").open("a") as log: log.write(json.dumps(args)+"\\n")
if args[:2] == ["pr","status"]: value = {}
elif args == ["issue","view","19","--repo",slug,"--json","title,body"]:
    value = dict(title="Check "+root.name,body="### Acceptance criteria\\n- [ ] 1. Verify "+root.name+".")
elif args == ["project","view",str(number),"--owner","org","--format","json"]:
    value = dict(id="P-"+root.name)
elif args == ["api","repos/"+slug+"/issues/19"]:
    value = dict(number=19,type=dict(name="Task"),labels=[])
elif args[:2] == ["api","graphql"]:
    query = next(arg for arg in args if arg.startswith("query="))
    if "pullRequests(" in query and "name="+root.name in args:
        data = dict(repository=dict(pullRequests=page([])))
    elif "labels(" in query and "name="+root.name in args:
        data = dict(repository=dict(issue=dict(number=19,issueType=dict(name="Task"),labels=page([]))))
    elif "projectV2(number:" in query and "number="+str(number) in args:
        data = dict(organization=dict(projectV2=dict(id="P-"+root.name,field=dict(id="F",options=[dict(id="O",name="Todo")]))))
    elif "projectItems(" in query and ("name="+root.name in args or "repo="+root.name in args):
        item = dict(id="I",isArchived=False,project=dict(id="P-"+root.name,number=number,owner=dict(login="org")),
                    status=dict(name=status.read_text()),fieldValueByName=dict(name=status.read_text()))
        data = dict(repository=dict(issue=dict(projectItems=page([item]))))
    elif "items(first:" in query and "project=P-"+root.name in args:
        data = dict(node=dict(items=page([])))
    elif "rateLimit{remaining}" in query: data = dict(rateLimit=dict(remaining=5000))
    else: sys.exit("unexpected query "+repr(args))
    value = dict(data=data)
elif args[:2] == ["project","item-edit"] and args[args.index("--project-id")+1]=="P-"+root.name:
    status.write_text("Todo")
    value = dict(id="I")
elif args == ["api","repos/"+slug+"/branches/"+branch]:
    value = {"commit":{"sha":subprocess.check_output(["git","rev-parse","HEAD"],text=True).strip()}}
elif args[:4] == ["pr","create","--base",branch]:
    print("https://github.com/"+slug+"/pull/7")
    sys.exit(0)
elif args[:3] == ["pr","view","https://github.com/"+slug+"/pull/7"]:
    value = {"baseRefName":branch,"mergeable":"MERGEABLE","number":7,"closingIssuesReferences":[]}
else: sys.exit("unexpected gh "+repr(args))
print(json.dumps(value))
'''

with tempfile.TemporaryDirectory() as tmp:
    base = Path(tmp)
    fake = base / "bin"
    fake.mkdir()
    gh = fake / "gh"
    gh.write_text(fake_gh)
    gh.chmod(0o755)
    env = {"HOME":tmp, "PATH":str(fake)+os.pathsep+os.environ["PATH"],
           "DIRECTOR_SETTINGS_DIR":tmp, "GIT_CONFIG_NOSYSTEM":"1"}
    for layout in ("embedded","shared"):
        root = base / layout
        projects = [root / name for name in ("alpha","beta")]
        shared = root / "machine"
        if layout == "shared":
            install(shared)
            (shared/"project.json").write_text('{"repository":{"slug":"decoy/wrong"}}')
        for project in projects:
            kit = project / ".process"
            kit.mkdir(parents=True)
            if layout == "embedded":
                install(kit)
            call(["git","init","-q"], project, env)
            call(["git","-c","user.name=Fixture","-c","user.email=fixture@invalid.test",
                  "commit","-q","--allow-empty","-m","fixture"],project,env)
            cfg = {"repository":{"slug":"org/"+project.name,"defaultBranch":"base-"+project.name,"host":"github"},
                   "tracker":{"owner":"org","number":4 if project.name=="alpha" else 5,"statuses":{},"statusField":"Status"},
                   "heavyRuns":{"slots":2,"timeZone":"America/New_York"},
                   "director":{"settings":{"openPrLimit":1 if project.name=="alpha" else 4,"memoryFloorGiB":0,"apiFloorPoints":0}}}
            (kit/"project.json").write_text(json.dumps(cfg))
            (project/"nested").mkdir()
            (project/"body").write_text("Review evidence.")
            (project/"plan").write_text("## Criterion 1\n\n> Verify "+project.name+".\n\nInspect the local configuration.\n\n## Scope\n\n- `src.py`\n")
            (project/"fixture-status").write_text("Todo")
            (project/"observed").write_text(json.dumps(dict(openPrs=2,load=0,freeMemoryGiB=128,apiPoints=10000)))
            (project/"state").write_text(json.dumps(dict(version=1,assignments=[],actions=[])))
        for project,other in (projects,projects[::-1]):
            kit = shared if layout=="shared" else project/".process"
            before_kit = snapshot(kit)
            before_other = snapshot(other)
            for place,cwd in (("root",project),("nested",project/"nested")):
                state = kit/"scripts/director-state"
                decision = "wait" if project.name=="alpha" else "launch"
                assert call([state,"decide","--observed",project/"observed"],cwd,env).startswith(decision+":")
                args = [state,"record","--state",project/"state","--phase","before",
                        "--id",place,"--task","1","--action",decision]
                call(args,cwd,env)
                contents = (project/"state").read_bytes()
                assert json.loads(contents)["actions"][-1]["action"] == decision
                assert "already has" in call(args,cwd,env,2)
                assert contents == (project/"state").read_bytes()
                cases.append(dict(issue=2857,layout=layout,project=project.name,cwd=place,result=decision))
                opener = kit/"scripts/open-pr.sh"
                args = [opener,"--review","[performance review] fixture",project/"body"]
                assert "base-"+project.name in call(args,cwd,env)
                calls = (project/"calls").read_bytes()
                assert any(json.loads(line)[:4]==["pr","create","--base","base-"+project.name]
                           for line in calls.splitlines())
                call([opener,"--review","invalid",project/"body"],cwd,env,2)
                assert calls == (project/"calls").read_bytes()
                cases.append(dict(issue=2853,layout=layout,project=project.name,cwd=place,result="created PR 7"))
                writer = kit/"scripts/set-status.sh"
                (project/"fixture-status").write_text("Planned")
                assert "Todo" in call([writer,"19","Todo"],cwd,env)
                assert (project/"fixture-status").read_text()=="Todo"
                calls=(project/"calls").read_bytes()
                call([writer,"19","Done"],cwd,env,2)
                assert calls == (project/"calls").read_bytes()
                cases.append(dict(issue=2852,layout=layout,project=project.name,cwd=place,result="set and read back Todo"))
                launch = kit/"scripts/launch-rules"
                assert "launch" in call([launch,"19"],cwd,env)
                cases.append(dict(issue=2858,layout=layout,project=project.name,cwd=place,result="admission snapshot"))
                planner = kit/"scripts/plan-review"
                path = Path(call([planner,"path","19"],cwd,env).strip())
                assert path == project.resolve()/".process-records/plans"/("issue-19-check-"+project.name+".json"), path
                assert "covers every acceptance criterion" in call([planner,"check","19",project/"plan"],cwd,env)
                assert "no approved plan" in call([planner,"gate","19"],cwd,env,2)
                cases.append(dict(issue=2843,layout=layout,project=project.name,cwd=place,result="checked plan and refused unapproved gate"))
                inbox, replies = project/"requests",project/"replies"
                inbox.mkdir(exist_ok=True)
                replies.mkdir(exist_ok=True)
                operations = []
                stop = threading.Event()
                def broker():
                    while not stop.wait(.015):
                        incoming = inbox/"request"
                        if not incoming.exists():
                            continue
                        packet=json.loads(incoming.read_bytes())
                        incoming.unlink()
                        operation=packet["operation"]
                        operations.append(operation)
                        result={"brief":{"project":"org/"+project.name,"owner":{"terminal":"t1"}}}
                        if operation=="dispatch":
                            assert packet["issue"]==19
                            result={"id":"a"*64,"terminal":"t2","status":"delivered"}
                        reply=replies/packet["nonce"]
                        temp=replies/"writing"
                        temp.write_text(json.dumps(dict(nonce=packet["nonce"],accepted=True,result=result)))
                        temp.replace(reply)
                thread=threading.Thread(target=broker,daemon=True)
                thread.start()
                try:
                    args=[kit/"adapters/herdr/herdr-adapter","start","--repo",os.path.relpath(project,cwd),
                          "--name","issue-19-fixture","--session","org/"+project.name,"--agent","claude",
                          "--prompt-file",project/"body"]
                    host=dict(env,PROCESS_DIRECTOR_REQUESTS=str(inbox),PROCESS_DIRECTOR_REPLIES=str(replies))
                    assert json.loads(call(args,cwd,host))["delivery"]=="delivered"
                    args[args.index("--session")+1]="org/"+other.name
                    assert "different project" in call(args,cwd,host,3)
                    assert operations==["resume","dispatch","resume"]
                finally:
                    stop.set()
                    thread.join()
                cases.append(dict(issue=2859,layout=layout,project=project.name,cwd=place,result="dispatched owned issue and refused other project"))
            assert snapshot(kit)==before_kit
            assert snapshot(other)==before_other
print(f"{len(cases)} verified entry-point cases")
