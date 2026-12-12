import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from kit.runtime import native_plan_record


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
