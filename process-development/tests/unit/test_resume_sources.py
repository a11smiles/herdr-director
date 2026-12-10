from pathlib import Path
import subprocess
import tempfile
import unittest

from kit.runtime.dispatch import reserve
from test_effects import MemoryStore


class ResumeSourcesTests(unittest.TestCase):
    def test_live_sources_decide_recovery_for_each_assigned_task_independently(self):
        from kit.runtime.resume_sources import observe_tasks
        with tempfile.TemporaryDirectory() as tmp:
            repo=Path(tmp)
            def git(*args):
                return subprocess.check_output(["git","-C",repo,*args],text=True,stderr=subprocess.PIPE).strip()
            git("init","-qb","main")
            git("-c","user.name=test","-c","user.email=test@localhost","commit","--allow-empty","-qm","base")
            head=git("rev-parse","HEAD")
            git("remote","add","origin",str(repo))
            owner=dict(machine="m",terminal="t1")
            state=MemoryStore().state
            state.update(owner=owner,tasks={})
            for issue in (1804,1805,1806):
                action=reserve(state,issue,"development","send",1)
                state["tasks"][str(issue)]=dict(stage="development",active=action["id"],source=dict(ref="refs/heads/main",revision=head))
            state["tasks"]["1805"]["publication"]=dict(pr=71,head=head)
            cfg=dict(worktree=str(repo),project="o/r")
            binding=dict(root=str(repo),slug="o/r",branch="main")
            def pulls(_,n):
                return dict(state="OPEN",pulls=[dict(pr=71,state="OPEN",head="b"*40)] if n==1805 else [])
            def status(_,n):
                if n==1806:
                    raise OSError("tracker offline")
                return "In Progress"
            prior=state["tasks"]["1804"]["active"]
            state["workerLaunchParents"]={prior:"t9"}
            def observe_worker(key,parent,checkout):
                self.assertEqual(parent,"t9" if key==prior else owner["terminal"])
                return None
            measured=observe_tasks(cfg,binding,state,status=status,pulls=pulls,worker=observe_worker)
            self.assertEqual(measured["1804"]["next"],"recover-dispatch")
            self.assertEqual(measured["1804"]["refHead"],head)
            self.assertEqual(measured["1805"]["next"],"reconcile-pull-request")
            self.assertEqual(measured["1806"]["next"],"verify-tracker")
