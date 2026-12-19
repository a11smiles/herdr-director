import hashlib
import fcntl
import json
import os
from pathlib import Path
import subprocess
import shutil
import sys
import time
import tempfile
import unittest
from unittest.mock import patch
from kit.runtime.build_checks import run_train_step, verify_build
from kit.runtime.plans import save_bytes


class TrainBuildTests(unittest.TestCase):
    def test_killed_wrapper_reclaims_only_its_disposable_workload(self):
        kit = Path(__file__).resolve().parents[2]/"kit"
        image = subprocess.check_output(["docker","image","inspect","--format","{{.Id}}","python:3.14-slim"],text=True).strip()
        with tempfile.TemporaryDirectory(dir=os.environ.get("PROCESS_TEST_SHORT")) as temp:
            root = Path(temp)
            scripts = root/".process/scripts"
            scripts.mkdir(parents=True)
            for name in ("heavy-lock","heavy-lock.py"):
                shutil.copy2(kit/"scripts"/name,scripts/name)
            (scripts.parent/"runtime").symlink_to(kit/"runtime",target_is_directory=True)
            slots = root/"slots"
            (scripts.parent/"project.json").write_text(json.dumps({"heavyRuns":{"slots":2,"lockDir":str(slots),
                                                                                "orphanReclaimSeconds":8}}))
            (root/"python3").symlink_to(sys.executable)
            env = dict(os.environ,PATH=str(root)+os.pathsep+os.environ["PATH"],DIRECTOR_SETTINGS_DIR=str(root))
            endpoint = subprocess.check_output(["docker","context","inspect","--format","{{.Endpoints.docker.Host}}"],
                                               text=True).strip()
            env["DOCKER_CONFIG"] = str(root/"docker-config")
            env.pop("DOCKER_CONTEXT",None)
            env.pop("DOCKER_HOST",None)
            for name,host in (("original",endpoint),("offline","unix://"+str(root/"absent.sock"))):
                subprocess.run(["docker","context","create",name,"--docker","host="+host],env=env,
                               check=True,capture_output=True)
            def select(name):
                subprocess.run(["docker","context","use",name],env=env,check=True,capture_output=True)
            select("original")
            def command(wait,*args):
                return [str(scripts/"heavy-lock"),"--wait",str(wait),"--disposable",image,*args]
            refusal = root/"refusal"
            absent = command(0,"true")
            absent[4] = "sha256:"+hashlib.sha256(os.urandom(32)).hexdigest()
            failed = subprocess.run(absent,cwd=root,env=dict(env,HEAVY_LOCK_REFUSAL_FILE=str(refusal)),
                                    capture_output=True,timeout=15)
            self.assertEqual(failed.returncode,2,failed.stderr)
            self.assertIn("failed to create",refusal.read_text())
            probe = ("import os,subprocess,time; assert os.getuid()==65534; "
                     "subprocess.Popen(['sleep','90'],start_new_session=True); print('READY',flush=True); time.sleep(90)")
            owner = subprocess.Popen(command(0,"python","-c",probe),cwd=root,env=env,
                                     stderr=subprocess.PIPE,text=True)
            identity = None
            try:
                until = time.monotonic()+25
                while time.monotonic()<until:
                    if owner.poll() is not None:
                        self.fail(owner.stderr.read())
                    try:
                        entry = json.loads((slots/"slot-1").read_bytes())["command"]
                    except (FileNotFoundError,ValueError):
                        entry = []
                    if entry[:1]==["disposable container"]:
                        identity = entry[1]
                        if b"READY" in subprocess.run(["docker","logs",identity],capture_output=True).stdout:
                            break
                    time.sleep(.05)
                else:
                    self.fail("disposable child never became ready")
                since = int(time.time())-1
                select("offline")
                started = time.monotonic()
                owner.kill()
                owner.wait(timeout=2)
                early = subprocess.run(command(0,"true"),cwd=root,env=env,capture_output=True,timeout=3)
                self.assertEqual(early.returncode,3,early.stderr)
                with (slots/"slot-1").open("r+") as slot:
                    while True:
                        try:
                            fcntl.flock(slot,fcntl.LOCK_EX|fcntl.LOCK_NB)
                            break
                        except BlockingIOError:
                            self.assertLess(time.monotonic()-started,8)
                            time.sleep(.02)
                    self.assertLess(time.monotonic()-started,8)
                select("original")
                next_run = subprocess.run(command(10,"hostname"),cwd=root,env=env,capture_output=True,timeout=12)
                self.assertEqual(next_run.returncode,0,next_run.stderr)
                self.assertEqual(next_run.stderr.count(b"reclaimed slot-1"),1)
                self.assertIn(b"within bound",next_run.stderr)
                successor = next_run.stdout.decode().strip()
                self.assertRegex(successor,r"^[0-9a-f]{12}$")
                events = subprocess.check_output(["docker","events","--since",str(since),"--until",str(int(time.time())+1),
                                                  "--filter","type=container","--format","{{json .}}"],timeout=8)
                events = [json.loads(row) for row in events.splitlines()]
                retired, = [e["timeNano"] for e in events if e["Action"]=="destroy" and e["Actor"]["ID"]==identity]
                admitted, = [e["timeNano"] for e in events if e["Action"]=="start" and e["Actor"]["ID"].startswith(successor)]
                self.assertLess(retired,admitted)
                self.assertEqual(subprocess.check_output(["docker","ps","-aq","--no-trunc","--filter","id="+identity]),b"")
            finally:
                if owner.poll() is None:
                    owner.kill()
                owner.wait()
                owner.stderr.close()
                if identity:
                    subprocess.run(["docker","rm","-fv",identity],capture_output=True)

    def test_registered_build_runs_at_head_using_base_policy_and_keeps_measured_failure(self):
        cli = Path(__file__).resolve().parents[2]/"kit/bin/process-job"
        image = subprocess.check_output(["docker","image","inspect","--format","{{.Id}}","python:3.14-slim"],text=True).strip()
        with tempfile.TemporaryDirectory(dir=os.environ.get("PROCESS_TEST_SHORT")) as tmp:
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
