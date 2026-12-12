"""Exercise native start-task, plan gate and board status readback in a disposable project."""
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock,patch

from kit.runtime.config import project_binding
from kit.runtime.dispatch import Refused
from kit.runtime.plans import save_bytes
from kit.runtime.task_start import start_task
from kit.runtime.train_source import git
from test_matrix_tools import BASELINE,DEVELOPMENT


class ProjectStartTests(unittest.TestCase):
    def test_checked_in_start_suite_uses_typed_issues_and_the_private_readiness_client(self):
        from release_snapshot import staged_project
        with staged_project(DEVELOPMENT, os.environ["PROCESS_VETTING_MULTIPLI_CLONE"], BASELINE) as repo:
            with tempfile.TemporaryDirectory() as home:
                result = subprocess.run([sys.executable, "-IB", repo/".claude/scripts/tests/run_start_task.py"],
                                        cwd=repo, env=dict(os.environ, HOME=home), capture_output=True,
                                        text=True, timeout=1200)
                self.assertEqual(result.returncode, 0, result.stderr[-5000:])
                self.assertRegex(result.stderr, r"Ran 104 tests in [\d.]+s\s+OK\s*$")

    def test_approved_plan_starts_the_task_and_ancestors_through_the_native_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            repo=root/"project"
            repo.mkdir()
            archive=root/"tools.tar"
            git(os.environ["PROCESS_VETTING_MULTIPLI_CLONE"],"archive","--output="+str(archive),BASELINE,
                ".claude/scripts",".claude/hooks/lib",".process",".gitignore")
            subprocess.run(["tar","-xf",archive,"-C",repo],check=True)
            shutil.copyfile(DEVELOPMENT/"integration/multipli/.process/project.json",repo/".process/project.json")
            cases = []
            for entry in (".claude/scripts/start-task.sh",".claude/scripts/start_task.py",".claude/scripts/set-status.sh",
                          ".claude/scripts/set_status.py",".process/scripts/set-status.sh",".process/scripts/plan-review"):
                case = json.loads((DEVELOPMENT/"tests/contracts"/("overlay__"+entry.replace("/","__")+".json")).read_bytes())
                self.assertEqual(case["entry"],entry)
                shutil.copy2(DEVELOPMENT/"integration/multipli"/entry,repo/entry)
                cases.append(case)
            shutil.copy2(DEVELOPMENT/"integration/multipli/.process/scripts/plan_review.py",repo/".process/scripts/plan_review.py")
            export=DEVELOPMENT/"integration/multipli/.process/scripts/set_status.py"
            self.assertEqual(export.read_bytes(),(DEVELOPMENT/"kit/scripts/set_status.py").read_bytes())
            shutil.copyfile(export,repo/".process/scripts/set_status.py")
            for module in ("train_project.py","board.py","gh_process.py","agent_logs.py"):  # set_status.py imports these
                shutil.copy2(DEVELOPMENT/"kit/scripts"/module,(repo/".process/scripts")/module)
            git(repo,"init","-qb","main","--template=")
            git(repo,"add",".")
            git(repo,"-c","user.name=Fixture","-c","user.email=fixture@localhost","commit","-qm","candidate")
            git(repo,"remote","add","origin",repo.as_uri())
            with patch.object(sys,"path",sys.path.copy()), patch.dict(sys.modules):
                fixture=runpy.run_path(str(repo/".claude/scripts/tests/run_start_task.py"))
            env=fixture["with_issue"](dict(HOME=str(root),PATH=os.environ["PATH"],GH_HOST="fake.invalid",GH_TOKEN="fixture",
                                           FAKE_GH_STATE=str(root/"state.json"),FAKE_GH_LOG=str(root/"calls")))
            board=fixture["chain"]({3:"Planned",2:"Todo",1:"Planned"})
            for issue,kind in ((1,"Feature"),(2,"Requirement"),(3,"Task")):
                board["rest_issues"][str(issue)]["type"]=dict(name=kind)
            (root/"state.json").write_text(json.dumps(board))
            (root/"calls").touch()
            for case in cases:
                executable=repo/case["entry"]
                cli=[sys.executable,"-IB",executable] if executable.suffix==".py" else [executable]
                usage=subprocess.run([*cli,*case["argv"]],cwd=repo,env=env,text=True,capture_output=True)
                self.assertNotEqual(usage.returncode,0)
                self.assertIn(case["usage"],usage.stderr)
            self.assertFalse((root/"calls").read_text())
            native=fixture["plans"]
            live=dict(title=native.TASK_TITLE,body=native.body(native.TASK_CRITERIA))
            (root/"issue.json").write_text(json.dumps(live))
            digest=save_bytes(root/"plans",native.TASK_PLAN.encode())
            task=dict(approvedPlan=digest,stage="development",criteria=native.TASK_CRITERIA)
            action=dict(id="receipt",issue=3,stage="plan",plan=digest,status="settled",disposition="approved")
            state=dict(stages={"3/plan":["receipt"]},tasks={"3":task},actions={"receipt":action})
            source=dict(revision=git(repo,"rev-parse","HEAD"),repository=str(repo))
            runtime=root/".process/bin/process"
            runtime.parent.mkdir(parents=True)
            runtime.write_text("""#!/usr/bin/env python3
import argparse,json,os,sys
from pathlib import Path
root=Path(os.environ["HOME"])
parser=argparse.ArgumentParser()
parser.add_argument("command")
parser.add_argument("--project",required=True,type=Path)
parser.add_argument("--issue",type=int)
parser.add_argument("--requirement",type=int)
parser.add_argument("--check",action="store_true")
parser.add_argument("--for-start",action="store_true")
args=parser.parse_args()
if not (args.project/".process/project.json").is_file(): sys.exit(3)
if (args.command,args.issue,args.requirement,args.check) not in [
    ("task-ready",3,None,False),("assess-requirement",None,2,True)
]: sys.exit(3)
result=json.loads((root/"coverage.json").read_text())
if args.for_start and result.get("iterationMismatch"):
    result.update(ready=False,next="correct-task-placement")
result.update({"issue":3} if args.issue else {"requirement":2})
print(json.dumps(result))
sys.exit(0 if result["ready"] else 1)
""")
            runtime.chmod(0o755)
            coverage=root/"coverage.json"
            coverage.write_text(json.dumps(dict(issue=3,ready=False,next="correct-requirement")))
            with patch.dict(os.environ,env):
                def advance():
                    return start_task(project_binding(repo),state,3,source,root/"plans",root/"logs",Mock())
                with patch.object(sys,"path",sys.path.copy()):
                    search_path=list(sys.path)
                    with self.assertRaisesRegex(Refused,"project start command refused"):
                        advance()
                    def set_status(issue,status):
                        return subprocess.run([repo/".claude/scripts/set-status.sh",str(issue),status],cwd=repo,
                                              capture_output=True,text=True)
                    unknown = json.loads(json.dumps(board))
                    unknown["rest_issues"]["3"]["type"] = None
                    (root/"state.json").write_text(json.dumps(unknown))
                    untyped = set_status(3,"Planned")
                    self.assertEqual(untyped.returncode,2)
                    self.assertIn("needs a verified type",untyped.stderr)
                    (root/"state.json").write_text(json.dumps(board))
                    for issue,status in [(3,"In Progress"),(2,"Planned"),(3,"Planned")]:
                        direct=set_status(issue,status)
                        self.assertNotEqual(direct.returncode,0)
                        self.assertIn("correct-requirement",direct.stderr)
                    self.assertFalse(any("item-edit" in json.loads(line) for line in (root/"calls").read_text().splitlines()))
                    coverage.write_text(json.dumps(dict(ready=True,iterationMismatch=True)))
                    misplaced=set_status(3,"In Progress")
                    self.assertNotEqual(misplaced.returncode,0)
                    self.assertIn("correct-task-placement",misplaced.stderr)
                    for issue in [2,3]:
                        direct=set_status(issue,"Planned")
                        self.assertEqual(direct.returncode,0,direct.stderr)
                    coverage.write_text(json.dumps(dict(ready=True)))
                    (root/"state.json").write_text(json.dumps(board))
                    (root/"calls").write_text("")
                    result=advance()
                    self.assertEqual(sys.path,search_path)
                self.assertEqual((result["branch"],result["status"]),("issue-3-the-task","In Progress"))
                self.assertEqual(advance()["status"],"In Progress")
                changes=[call for call in map(json.loads,(root/"calls").read_text().splitlines()) if "item-edit" in call]
                self.assertEqual(len(changes),3)
                (root/"issue.json").write_text(json.dumps(dict(live,body=native.body(["Different outcome."]))))
                with self.assertRaisesRegex(Refused,"criteria changed"):
                    advance()
