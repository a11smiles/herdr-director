"""Read three independent Director journals after context loss and a remote outage."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from kit.runtime.alerts import queue_question
from kit.runtime.authority import Authority
from kit.runtime.director import claim
from kit.runtime.dispatch import new_state, reserve
from kit.runtime.journal import Journal, SignedJournal
from kit.runtime.receipts import ObservedHead


class ProjectRecoveryTests(unittest.TestCase):
    def test_fresh_clients_recover_only_their_project_when_one_remote_disappears(self):
        cli = Path(__file__).resolve().parents[2]/"kit/bin/process"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            key = root/"key"
            subprocess.run(["ssh-keygen","-q","-t","ed25519","-N","","-f",key],check=True)
            trust = root/"trust"
            trust.write_text("process-journal "+key.with_suffix(".pub").read_text())
            projects = []
            for index,machine in enumerate(("first","second","first"),1):
                slug = f"synthetic/project-{index}"
                home = root/machine
                project = root/str(index)
                subprocess.run(["git","init","-q",project],check=True)
                (project/".process").mkdir()
                (project/".process/project.json").write_text(json.dumps({"repository":{"slug":slug,"defaultBranch":"main"}}))
                remote = root/(str(index)+".git")
                subprocess.run(["git","init","--bare","-q",remote],check=True)
                state = new_state(slug)
                claim(state,machine,"director-"+str(index))
                receipt = reserve(state,index,"development","initial",state["epoch"])["id"]
                registry = home/".process/brokers"
                registry.mkdir(parents=True,exist_ok=True)
                config = registry/(hashlib.sha256(slug.encode()).hexdigest()+".json")
                cfg = dict(project=slug,machine=machine,remote=str(remote),cache=str(project/"cache"),
                           witness=str(project/"head"),allowedSigners=str(trust),signingKey=str(key),targets={})
                config.write_text(json.dumps(cfg))
                config.chmod(0o600)
                store = SignedJournal(Journal(cfg["cache"],str(remote)),slug,Authority(trust),key,ObservedHead(cfg["witness"]))
                store.append(None,state)
                packet = dict(project=slug,category="implementation",issue=index,action="choose-route",
                              measurement="observed",criteria=["fixture"],options=["A","B"],evidence=[],risk="high")
                question = queue_question(cfg,store,state["epoch"],packet,dict(route="owner"))
                projects.append((project,home,remote,slug,receipt,question,store.read()[0]))

            def read(index, *, available=True):
                project,home,remote,slug,receipt,question,revision = projects[index]
                env = dict(HOME=str(home),PATH=os.environ["PATH"],GIT_CONFIG_NOSYSTEM="1",GIT_CONFIG_GLOBAL=os.devnull)
                result = subprocess.run([cli,"status","--project",project],env=env,cwd=home,capture_output=True,text=True)
                if not available:
                    self.assertNotEqual(result.returncode,0)
                    self.assertIn("remote unavailable",result.stderr)
                    self.assertFalse(result.stdout)
                    return
                self.assertEqual(result.returncode,0,result.stderr)
                brief = json.loads(result.stdout)
                self.assertEqual((brief["project"],brief["owner"]["machine"]),(slug,home.name))
                self.assertEqual([row["receipt"] for row in brief["open"]],[receipt])
                self.assertEqual(brief["owner_questions"],[dict(id=question,issue=index+1,state="pending")])
                head = subprocess.check_output(["git","--git-dir",remote,"rev-parse","refs/heads/process-state"],text=True)
                self.assertEqual(head.strip(),revision)
                return brief

            before = [read(i) for i in range(3)]
            offline = projects[0][2].rename(root/"offline.git")
            read(0,available=False)
            self.assertEqual([read(1),read(2)],before[1:])
            offline.rename(projects[0][2])
            self.assertEqual([read(i) for i in range(3)],before)
