import json
from pathlib import Path
import subprocess
import sys
import unittest
from kit.runtime.dispatch import Refused,reserve
from kit.runtime.native_review_permits import consume,issue_permit
from kit.runtime.plan_history import progress
from test_effects import MemoryStore


class ReviewPermitPolicyTests(unittest.TestCase):
    def test_hook_leaves_unrelated_commands_alone_and_refuses_invalid_review_input(self):
        root=Path(__file__).resolve().parents[2]
        for directory in (root/"kit",root/"tests/fixtures/sample-project/.process"):
            hook=directory/"adapters/claude/hooks/review-limit.py"
            for raw,code in ((json.dumps(dict(tool_input=dict(command="git status"))),0),("{",2)):
                result=subprocess.run([sys.executable,"-IB",hook],input=raw,capture_output=True,text=True)
                self.assertEqual(result.returncode,code,result.stderr)
