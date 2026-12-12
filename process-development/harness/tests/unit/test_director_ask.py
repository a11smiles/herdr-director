import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


class DirectorAskTests(unittest.TestCase):
    def test_direct_and_indirect_calls_apply_the_project_ruling_before_any_alert(self):
        ask = Path(__file__).resolve().parents[2]/"integration/herdr-director/director/bin/director-ask"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            checkout = root/"ordinary-worktree"
            nested = checkout/"src"
            nested.mkdir(parents=True)
            def git(*args):
                subprocess.run(["git","-C",checkout,*args],check=True,capture_output=True)
            git("init","-qb","trunk")
            policy = checkout/".process/project/review-dispositions.json"
            policy.parent.mkdir(parents=True)
            (checkout/".process/project.json").write_text(json.dumps(dict(repository=dict(defaultBranch="trunk"))))
            policy.write_text('{"2359":42}')
            git("add",".")
            git("-c","user.name=Fixture","-c","user.email=fixture@localhost","commit","-qm","ruling")
            git("update-ref","refs/remotes/origin/trunk","HEAD")
            policy.write_text("{}")
            env = dict(os.environ, HC_TERMINAL_ID="fixture")
            def run(cmd, issue):
                return subprocess.run([*cmd,"question","Decision",f"Should #{issue} continue?","Continue"],
                                      input="1\n",cwd=nested,env=env,text=True,capture_output=True,timeout=10)
            for cmd in ([ask], ["sh","-c",'ask=$1; shift; "$ask" "$@"',"sh",ask]):
                result = run(cmd,2359)
                self.assertEqual(result.returncode,2,result.stderr)
                self.assertIn("#2359 has a recorded disposition",result.stderr)
                self.assertEqual(result.stdout,"")
                allowed = run(cmd,12359)
                self.assertEqual(allowed.returncode,0,allowed.stderr)
                self.assertIn("ANSWER question: Continue",allowed.stdout)
            from kit.runtime.alerts import advance_question, queue_question
            from test_effects import MemoryStore
            store = MemoryStore()
            store.state["owner"] = dict(machine="host",terminal="t1")
            cfg = dict(project="r",machine="host",witness=str(root/"head"),worktree=str(nested),
                       installedHerdr=str(ask.parents[2]))
            packet = dict(project="r",category="implementation",issue=2359,action="route",measurement="fixture",
                          criteria=["Check the text."],options=["Continue"],evidence="Earlier ruling.",risk="high")
            key = queue_question(cfg,store,1,packet,dict(route="owner"))
            commands = []
            def precheck(args,**kwargs):
                self.assertEqual(args[:2],[str(ask),"--check-disposition"])
                commands.append(args)
                return subprocess.run(args,**kwargs)
            for _ in range(2):
                settled=advance_question(cfg,store,key,precheck)
                self.assertEqual((settled["state"],settled["released"]),("superseded",True))
            self.assertEqual(len(commands),1)
            renamed = root/"2359-task"
            checkout.rename(renamed)
            nested = renamed/"src"
            self.assertEqual(run([ask],11).returncode,2)
