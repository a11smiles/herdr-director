import json
import hashlib
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime import native_plan_record


class ExistingPlanVerificationTests(unittest.TestCase):
    class Refusal(Exception):
        def __init__(self, code):
            self.code = code

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        record = Path(tmp.name) / "plan.json"
        record.write_bytes(b"approved plan")
        self.request = dict(root=tmp.name, tree=tmp.name, record=record.name, issue=7,
                            sha256=hashlib.sha256(record.read_bytes()).hexdigest(), program="native")
        self.diff = Mock(digest="measured-diff")
        self.diff.empty.return_value = False
        self.native = {name: Mock() for name in ("require_branch", "require_current_approval", "check_plan",
                                                 "require_findings", "require_scope", "require_conformance")}
        self.native.update(Refused=self.Refusal, fetch_issue=Mock(return_value=("Task", "body")),
                           issue_slug=Mock(return_value="task-7"), task_diff=Mock(return_value=self.diff),
                           load_valid_record=Mock(return_value=dict(approved=dict(version=1, sha256="approved"),
                                                                    versions=[dict(text="the plan")])))
        loader = patch.object(native_plan_record.runpy, "run_path", return_value=self.native)
        loader.start()
        self.addCleanup(loader.stop)

    def test_existing_nonempty_diff_records_exact_approval_scope_and_conformance(self):
        result = native_plan_record.verify_existing(self.request)
        self.assertEqual(result, dict(approved=True, scope=True, conforms=True, version=1,
                                      plan="approved", diff="measured-diff"))
        self.native["require_scope"].assert_called_once()
        self.native["require_conformance"].assert_called_once_with(7, self.native["load_valid_record"].return_value, self.diff)

    def test_rejected_conformance_preserves_the_verified_scope_only(self):
        self.native["require_conformance"].side_effect = self.Refusal(2)
        result = native_plan_record.verify_existing(self.request)
        self.assertEqual((result["approved"], result["scope"], result["conforms"]), (True, True, False))

    def test_unavailable_native_measurement_cannot_publish_a_verdict(self):
        self.native["require_branch"].side_effect = self.Refusal(1)
        with self.assertRaisesRegex(ValueError, "measurement unavailable"):
            native_plan_record.verify_existing(self.request)
        self.native["task_diff"].assert_not_called()


class NativePlanRecordTests(unittest.TestCase):
    def test_child_uses_its_project_module_and_refuses_changed_scope_before_git(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            program = root/"project_plan.py"
            program.write_text("def fetch_issue(root, issue): return 'Task', 'body'\n"
                               "def parse_criteria(issue, body): return [(1, 'Changed')]\n")
            request = dict(root=tmp,tree=str(root/"task"),program=str(program),issue=7,criteria=["Original"])
            reply = subprocess.run([sys.executable,"-I","-B",native_plan_record.__file__],
                                   input=json.dumps(request),text=True,capture_output=True,timeout=10)
            self.assertEqual(reply.returncode,2,reply.stderr)
            self.assertIn("criteria changed",json.loads(reply.stdout)["refusal"])
            self.assertFalse((root/"task").exists())
