from pathlib import Path
import os
import subprocess
import sys
import tempfile
import unittest

from kit.runtime.exemptions import review_exemptions,screen_train,Refused


class ExemptionReviewTests(unittest.TestCase):
    def test_unapproved_violation_on_a_task_without_a_milestone_keeps_its_drop(self):
        development = Path(__file__).resolve().parents[2]
        project = development / "tests/fixtures/sample-project"
        code = """
from types import SimpleNamespace
from unittest.mock import patch
import sys
sys.path.insert(0, sys.argv[1])
import record_exemption as recorder
verdict = SimpleNamespace(pr=2126, needs=["seventh unapproved change"])
with patch.object(recorder, "open_question", return_value=None), patch.object(recorder.subprocess, "run") as create:
    result = recorder.file_question(verdict, 2081, {"milestone": None, "labels": []})
    assert result == (2, "question not filed: task #2081 has no milestone")
    create.assert_not_called()
"""
        subprocess.run([sys.executable, "-IBc", code, str(development / "kit/scripts")],
                       env=dict(os.environ, PROCESS_PROJECT_ROOT=str(project)), check=True)

    def test_train_screen_uses_the_project_command_and_requires_exact_joined_heads(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            binding = dict(root=tmp,project={"train":{"exemptionVerifier":"verify"}})
            program = root/"verify"
            head = "a"*40
            prs = [dict(pr=2,head=head),dict(pr=3,head="b"*40)]
            program.write_text("#!/bin/sh\n[ \"$1 $2 $3 $4 $5 $6 $7\" = 'verify-train 2 3 --apply --train train/test --report' ] || exit 3\n"
                               "echo 'drop reason for #3' > \"$8\"\necho 'verify-train: include: #2@"+head+"'\n"
                               "echo 'verify-train: 1 joined, 1 dropped, 0 errors'\nexit 2\n")
            program.chmod(0o755)
            with (root/"lock").open("w") as lock:
                self.assertEqual(screen_train(binding,"train/test",prs,lock.fileno()),
                                 dict(joined=prs[:1],report="drop reason for #3\n"))
                prs[0]["head"] = "c"*40
                with self.assertRaises(Refused):
                    screen_train(binding,"train/test",prs,lock.fileno())

    def test_readonly_command_preserves_report_and_refuses_changed_head(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            binding = dict(root=tmp,project={"train":{"exemptionVerifier":"verify"}})
            program = root/"verify"
            head = "a"*40
            def report(code,include,totals):
                text = f"verify-train: include: {include}\nverify-train: {totals}\n"
                program.write_text("#!/bin/sh\n[ \"$#:$1:$2\" = '2:verify-train:19' ] || exit 3\n"
                                   + "cat <<'REPORT'\n"+text+"REPORT\nexit "+str(code)+"\n")
                program.chmod(0o755)
                return text
            text = report(0,"#19@"+head,"1 joined, 0 dropped, 0 errors")
            self.assertEqual(review_exemptions(binding,19,head),dict(required=True,eligible=True,report=text))
            with self.assertRaises(Refused):
                review_exemptions(binding,19,"b"*40)
            text = report(2,"none","0 joined, 1 dropped, 0 errors")
            self.assertEqual(review_exemptions(binding,19,head),dict(required=True,eligible=False,report=text))
            report(3,"none","0 joined, 0 dropped, 1 errors")
            with self.assertRaises(Refused):
                review_exemptions(binding,19,head)
