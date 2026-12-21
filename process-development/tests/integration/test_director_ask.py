import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from tests.unit.launched import past_interpreter
from kit.runtime.alerts import advance_question, queue_question
from tests.unit.test_effects import MemoryStore


class DirectorAskTests(unittest.TestCase):
    def test_direct_and_indirect_calls_apply_the_project_ruling_before_any_alert(self):
        installed=Path(__file__).resolve().parents[2]
        ask=installed/"director/bin/director-ask"
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            project=root/"ordinary"
            nested=project/"src"
            nested.mkdir(parents=True)
            def git(*args):
                subprocess.run(["git","-C",project,*args],capture_output=True,check=True)
            git("init","-qb","trunk")
            config=project/".process/project.json"
            config.parent.mkdir()
            config.write_text(json.dumps(dict(repository=dict(defaultBranch="trunk"))))
            policy=project/".process/project/review-dispositions.json"
            policy.parent.mkdir()
            policy.write_text('{"2359":42}')
            git("add",".")
            git("-c","user.name=Fixture","-c","user.email=test@localhost","commit","-qm","ruling")
            git("update-ref","refs/remotes/origin/trunk","HEAD")
            policy.write_text("{}")
            def request(command,issue):
                return subprocess.run([*command,"question","Decision",f"Should #{issue} continue?","Continue"],
                                      env=dict(os.environ,HC_TERMINAL_ID="fixture"),input="1\n",cwd=nested,
                                      capture_output=True,text=True,timeout=10)
            for command in ([ask],["sh","-c",'exec "$@"',"sh",ask]):
                refused=request(command,2359)
                self.assertEqual((refused.returncode,refused.stdout),(2,""))
                self.assertIn("#2359 has a recorded disposition",refused.stderr)
                allowed=request(command,12359)
                self.assertEqual(allowed.returncode,0,allowed.stderr)
                self.assertIn("ANSWER question: Continue",allowed.stdout)
            store=MemoryStore()
            store.state["owner"]=dict(machine="host",terminal="t1")
            cfg=dict(project="r",machine="host",witness=str(root/"head"),worktree=str(nested),installedHerdr=str(installed))
            packet=dict(project="r",category="implementation",issue=2359,action="route",measurement="fixture",
                        criteria=["Check the text."],options=["Continue"],evidence="Earlier ruling.",risk="high")
            key=queue_question(cfg,store,1,packet,dict(route="owner"))
            calls=[]
            def precheck(args,**kwargs):
                self.assertEqual(past_interpreter(args)[:2],[str(ask),"--check-disposition"])
                calls.append(args)
                return subprocess.run(args,**kwargs)
            for _ in range(2):
                answer=advance_question(cfg,store,key,precheck)
                self.assertEqual((answer["state"],answer["released"]),("superseded",True))
            self.assertEqual(len(calls),1)
            renamed=root/"2359-task"
            project.rename(renamed)
            nested=renamed/"src"
            self.assertEqual(request([ask],11).returncode,2)
