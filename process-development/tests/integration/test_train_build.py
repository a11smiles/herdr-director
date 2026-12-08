import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from kit.runtime.build_checks import run_train_step, verify_build
from kit.runtime.plans import save_bytes


class TrainBuildTests(unittest.TestCase):
    def test_registered_build_runs_at_head_using_base_policy_and_keeps_measured_failure(self):
        cli = Path(__file__).resolve().parents[2]/"kit/bin/process-job"
        image = subprocess.check_output(["docker","image","inspect","--format","{{.Id}}","python:3.14-slim"],text=True).strip()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def git(*args):
                return subprocess.check_output(["git","-C",root,*args],text=True).strip()
            git("init","-qb","main")
            git("config","user.email","fixture@example.test")
            git("config","user.name","fixture")
            project = root/".process/project"
            project.mkdir(parents=True)
            registration = dict(repository=dict(slug="example/build",defaultBranch="main"))
            policy = project.parent/"project.json"
            commands = [["python","check.py"],["python","-c","print('second')"]]
            policy.write_text(json.dumps(dict(registration,
                gate=[dict(id="compile",command=commands[0]),dict(id="light",command=commands[1])],
                train=dict(buildRows=["compile","light"],loadAdmission=dict(rows=["compile"],limit=1000000)))))
            git("add",".")
            git("commit","-qm","Test base policy")
            base = git("rev-parse","HEAD")
            git("update-ref","refs/remotes/origin/main",base)
            policy.write_text(json.dumps(dict(registration,train=dict(buildCommands=[["false"]]))))
            (root/"check.py").write_text("import os,pathlib\nassert os.getuid()==65534\n"
                "assert not os.getenv('BUILD_SENTINEL')\nassert not pathlib.Path('local-only').exists()\nprint('train head')\n")
            git("add",".")
            git("commit","-qm","Build input")
            (root/"local-only").touch()
            def verify():
                head = git("rev-parse","HEAD")
                result = subprocess.run([cli,"verify-build","--project",root,"--head",head,"--base",base,"--image",image,
                    "--evidence-dir",root/"logs"],env=dict(os.environ,BUILD_SENTINEL="private"),capture_output=True,text=True)
                self.assertNotEqual(result.returncode,0)
                self.assertIn("owning Director",result.stderr)
                with patch.dict(os.environ, BUILD_SENTINEL="private"):
                    report = run_train_step(lambda:"fixture-owner",lambda:verify_build(
                        dict(root=root,slug="example/build",branch="main"),base,head,image,
                        archive=lambda log:save_bytes(root/"logs",log)))
                self.assertEqual(report["head"],head)
                row = report["checks"][0]
                self.assertEqual(row["admissionWaits"],[])
                log = (root/"logs"/row["log"]).read_bytes()
                self.assertEqual(hashlib.sha256(log).hexdigest(),row["log"])
                return int(not report["passed"]),report,log
            code,report,log = verify()
            self.assertEqual(code,0,log)
            self.assertTrue(report["passed"])
            self.assertEqual([r["command"] for r in report["checks"]],commands)
            self.assertIn(b"train head",log)
            (root/"check.py").write_text("print('build failed')\nraise SystemExit(17)\n")
            git("commit","-qam","Fail first build")
            code,report,log = verify()
            self.assertEqual((code,report["passed"],[r["exit"] for r in report["checks"]]),(1,False,[17]))
            self.assertIn(b"build failed",log)
