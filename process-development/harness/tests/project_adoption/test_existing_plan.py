"""Verify a previously approved PR diff with the project's real archived plan gate."""
import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime.config import project_binding
from kit.runtime.migration import existing_plan_gate, inspect_plan_records
from kit.runtime.train_source import git
from test_matrix_tools import BASELINE, DEVELOPMENT


class ExistingPlanTests(unittest.TestCase):
    def test_native_conformance_is_reused_only_for_the_recorded_bytes_on_the_actual_pr(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root/"project"
            repo.mkdir()
            archive=root/"baseline.tar"
            git(os.environ["PROCESS_VETTING_MULTIPLI_CLONE"],"archive","--output="+str(archive),BASELINE,
                ".claude/scripts",".claude/hooks/lib",".process",".gitignore")
            subprocess.run(["tar","-xf",archive,"-C",repo],check=True)
            shutil.copyfile(DEVELOPMENT/"integration/multipli/.process/project.json",repo/".process/project.json")
            git(repo,"init","-qb","main","--template=")
            def commit(message):
                git(repo,"add","-f",".")
                git(repo,"-c","user.name=Fixture","-c","user.email=fixture@localhost","commit","-qm",message)
                return git(repo,"rev-parse","HEAD")
            base=commit("trusted checker")
            git(repo,"remote","add","origin",repo.as_uri())
            git(repo,"update-ref","refs/remotes/origin/main",base)
            with patch.object(sys,"path",sys.path.copy()), patch.dict(sys.modules):
                fixture=runpy.run_path(str(repo/".claude/scripts/tests/run_start_task.py"))
            plans=fixture["plans"]
            world=plans.Worktree.at(str(root/"world"))
            branch=plans.TASK_BRANCH
            git(repo,"switch","-qc",branch)
            path=repo/".process-records/plans"/(branch+".json")
            path.parent.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(world.record_file,path)
            (repo/"a.py").write_text("one = 1\n")
            commit("approved scope")
            with patch.object(sys,"path",sys.path.copy()), patch.dict(sys.modules):
                native=runpy.run_path(str(repo/".process/scripts/plan_review.py"))
                diff=native["task_diff"](str(repo),str(path.relative_to(repo)))
            record=json.loads(path.read_bytes())
            record["conformance"]=[dict(diffSha256=diff.digest,approvedVersion=1,result="conforms",reviewer="codex",
                                        reviewerVersion="fixture",at="2026-12-01T00:00:00Z",text="CONFORMANCE: CONFORMS")]
            path.write_text(json.dumps(record))
            first=commit("record existing conformance")
            (repo/"a.py").write_text("one = 2\n")
            second=commit("different implementation")
            git(repo,"switch","-q","main")
            binding=project_binding(repo)
            env=fixture["with_issue"](dict(HOME=tmp,PATH=os.environ["PATH"]))
            (root/"issue.json").write_text(json.dumps(dict(title=plans.TASK_TITLE,body=plans.body(plans.TASK_CRITERIA))))
            with patch.dict(os.environ,env):
                def verify(head):
                    git(repo,"update-ref","refs/pull/8/head",head)
                    pr=dict(pr=8,branch=branch,head=head,delivery=dict(base=base))
                    pr["planRecords"]=inspect_plan_records(binding,pr,3)
                    return existing_plan_gate(binding,3,pr)
                accepted=verify(first)
                self.assertTrue(accepted["approved"] and accepted["scope"] and accepted["conforms"])
                self.assertEqual(accepted["plan"],hashlib.sha256(plans.TASK_PLAN.encode()).hexdigest())
                changed=verify(second)
                self.assertTrue(changed["approved"] and changed["scope"])
                self.assertFalse(changed["conforms"])
                self.assertNotEqual(accepted["diff"],changed["diff"])
