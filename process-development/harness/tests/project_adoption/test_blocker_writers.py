"""Run the project's native dependency fixtures against the staged project writers."""
import os
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from test_matrix_tools import BASELINE, DEVELOPMENT
from release_snapshot import staged_project


class NativeBlockerTests(unittest.TestCase):
    def verify_writer(self, verb):
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        with staged_project(DEVELOPMENT, repository, BASELINE) as checkout, tempfile.TemporaryDirectory() as home:
            env = dict(HOME=home, PATH=os.defpath, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
            for name in (verb+"-issue.sh", verb+"_issue.py"):
                contract = json.loads((DEVELOPMENT/"tests/contracts"/("overlay__.claude__scripts__"+name+".json")).read_bytes())
                command = checkout/contract["entry"]
                args = [sys.executable, "-IB", command] if name.endswith(".py") else [command]
                probe = subprocess.run([*args, *contract["argv"]], cwd=checkout, env=env, capture_output=True, text=True)
                self.assertEqual((probe.returncode, probe.stdout), (contract["status"], ""))
                self.assertTrue(probe.stderr.startswith(contract["usage"]), probe.stderr)
            args = [sys.executable, "-IB", checkout/contract["suite"]]
            if verb == "new":
                args.append(checkout/".claude/scripts/new-issue.sh")
            result = subprocess.run(args, cwd=checkout, env=env, capture_output=True, text=True, timeout=1500)
            self.assertEqual(result.returncode, 0, result.stderr[-5000:])
            self.assertRegex(result.stderr, rf"Ran {contract['baselineCases']} tests in [\d.]+s\s+OK\s*$")

    def test_edit_issue_export_uses_valid_dependency_types_and_verifies_writes(self):
        self.verify_writer("edit")

    def test_new_issue_export_validates_the_request_and_reads_back_created_items(self):
        self.verify_writer("new")

    def test_writer_refuses_invalid_edges_and_removes_only_the_named_dependency(self):
        revision="814ae18c137ab888e09a2ddc835b4451dae757b4"
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            archive=root/"native.tar"
            subprocess.run(["git","-C",os.environ["PROCESS_VETTING_MULTIPLI_CLONE"],"archive","--output="+str(archive),
                            revision,".claude/scripts",".claude/hooks/lib",".process"],check=True)
            subprocess.run(["tar","-xf",archive,"-C",root],check=True)
            scripts=root/".claude/scripts"
            for name in ("new_issue.py","edit_issue.py"):
                shutil.copyfile(DEVELOPMENT/"integration/multipli/.claude/scripts"/name,scripts/name)
            run=subprocess.run([sys.executable,"-IB",scripts/"tests/run_edit_issue.py","LinkTests","-v"],cwd=root,
                               env=dict(os.environ,HOME=tmp),capture_output=True,text=True,timeout=240)
            self.assertEqual(run.returncode,0,run.stderr)
            for case in ("test_blocking_question_must_name_the_target_in_what_it_blocks",
                         "test_cross_feature_requirement_edit_links_only_the_features",
                         "test_unblock_removes_only_the_selected_edge_and_can_be_repeated",
                         "test_unblock_fails_when_readback_still_lists_the_blocker"):
                self.assertIn(case,run.stderr)
            case="TaskBoundaryTests.test_a_question_or_a_bug_under_the_same_requirement_is_not_a_task_blocker"
            create=subprocess.run([sys.executable,"-IB",scripts/"tests/run_new_issue.py",scripts/"new-issue.sh",case,"-v"],cwd=root,
                                  env=dict(os.environ,HOME=tmp),capture_output=True,text=True,timeout=60)
            self.assertEqual(create.returncode,0,create.stderr)
