from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ENTRY=Path(__file__).resolve().parents[2]/"kit/scripts/director-state"


class DirectorStateTests(unittest.TestCase):
    def test_concurrent_before_and_after_survive_as_valid_private_trace(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            state=root/"state.json"
            state.write_text(json.dumps(dict(version=1,actions=[],assignments=[])))
            cfg=root/".process/project.json"
            cfg.parent.mkdir()
            cfg.write_text("{}")
            env=dict(os.environ,HOME=tmp,PROCESS_PROJECT_ROOT=tmp)
            def call(*args):
                return subprocess.run([ENTRY,*args],env=env,cwd=root,text=True,capture_output=True,timeout=15)
            def pair(n):
                for phase,extra in (("before",["--task",str(n),"--action","handoff"]),
                                    ("after",["--result","delivered"])):
                    result=call("record","--state",state,"--phase",phase,"--id","handoff-"+str(n),*extra)
                    self.assertEqual(result.returncode,0,result.stderr)
            with ThreadPoolExecutor(max_workers=3) as pool:
                list(pool.map(pair,range(1,7)))
            acts=json.loads(state.read_bytes())["actions"]
            self.assertEqual(len(acts),12)
            for n in range(1,7):
                self.assertEqual([a["phase"] for a in acts if a["task"]==n],["before","after"])
            self.assertEqual(state.stat().st_mode&0o777,0o600)
            self.assertEqual(call("check","--state",state).stdout,"ok\n")
            before=state.read_bytes()
            duplicate=call("record","--state",state,"--phase","after","--id","handoff-3","--result","second")
            self.assertEqual(duplicate.returncode,2)
            self.assertEqual(state.read_bytes(),before)

    def test_recovery_never_runs_programs_from_legacy_callback_arguments(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            sentinel=root/"callback"
            sentinel.write_text('#!/bin/sh\ntouch "$HOME/called"\n')
            sentinel.chmod(0o755)
            env=dict(os.environ,HOME=tmp,PROCESS_DIRECTOR_REQUESTS=tmp+"/absent",PROCESS_DIRECTOR_REPLIES=tmp+"/absent",
                     PROCESS_PROJECT_ROOT=tmp)
            result=subprocess.run([ENTRY,"resume","--state",str(root/"state"),"--alive",sentinel,"--relaunch",sentinel],
                                  env=env,cwd=root,text=True,capture_output=True,timeout=5)
            self.assertEqual(result.returncode,2)
            self.assertFalse((root/"called").exists())
