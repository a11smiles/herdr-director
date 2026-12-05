"""Run shared project commands from a private root with spaces and unrelated current directories."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]


class PortableProjects(unittest.TestCase):
    def test_two_projects_use_one_install_and_only_their_own_optional_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root/"account with spaces"
            private = home/".process"
            files = json.loads((ROOT/"packaging/bundle-files.json").read_bytes())
            expected = {}
            payload = private/"releases"/"staging"
            for name in files:
                target = payload/name
                target.parent.mkdir(parents=True,exist_ok=True)
                shutil.copy2(ROOT/"kit"/name,target)
                expected[name] = {"sha256":hashlib.sha256(target.read_bytes()).hexdigest(),
                                  "mode":0o755 if target.stat().st_mode & 0o111 else 0o644}
            data = json.dumps({"format":1,"files":expected},sort_keys=True,separators=(",",":")).encode()
            digest = hashlib.sha256(data).hexdigest()
            (payload/"release-manifest.json").write_bytes(data)
            payload = payload.rename(payload.parent/digest)
            (private/"current").symlink_to(payload)
            (private/"bin").mkdir()
            cli = private/"bin/process"
            shutil.copy2(ROOT/"packaging/process-bootstrap",cli)
            projects = []
            for name,branch in (("one","main"),("two","trunk")):
                project = root/(name+" project")
                subprocess.run(["git","init","-qb",branch,project],check=True)
                settings = project/".process/project.json"
                settings.parent.mkdir()
                settings.write_text(json.dumps({"repository":{"slug":"portable/"+name,"defaultBranch":branch},
                                               "director":{"settings":{"openPrLimit":1 if name=="one" else 4}}}))
                projects.append(project)
            observed = root/"current load.json"
            observed.write_text(json.dumps(dict(openPrs=2,freeMemoryGiB=128,load=0,apiPoints=10000)))
            env = dict(PATH=os.defpath,HOME=str(home))
            for project,other in zip(projects,reversed(projects)):
                target = json.loads((project/".process/project.json").read_bytes())["repository"]
                report = subprocess.check_output([cli,"inspect","--project",project],cwd=other,env=env,text=True)
                self.assertEqual(json.loads(report),dict(root=str(project),slug=target["slug"],branch=target["defaultBranch"]))
                selected = dict(env,PROCESS_PROJECT_ROOT=str(project))
                decision = subprocess.check_output([cli,"entry","director-state","decide","--observed",observed,
                                                    "--at","2026-12-04T10:00:00-05:00"],cwd=other,env=selected,text=True)
                self.assertTrue(decision.startswith("wait:" if project==projects[0] else "launch:"),decision)
                cleanup = subprocess.run([private/"current/scripts/run-cleanup","start"],cwd=other,env=selected,
                                         capture_output=True,text=True)
                self.assertEqual(cleanup.returncode,0,cleanup.stderr)
                self.assertIn("cleanup is off",cleanup.stdout)
                self.assertEqual(sorted(p.name for p in (project/".process").iterdir()),["project.json"])
