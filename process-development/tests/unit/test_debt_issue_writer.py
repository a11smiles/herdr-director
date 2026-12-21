import json
from pathlib import Path
import runpy
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from kit.runtime import settings


from launched import past_interpreter  # noqa: E402


class DebtIssueWriterTests(unittest.TestCase):
    def setUp(self):
        scripts = Path(settings.__file__).resolve().parents[1] / "scripts"
        with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules):
            self.writer = runpy.run_path(str(scripts / "new_issue.py"))
        self.spec = SimpleNamespace(kind="Requirement", status="Todo", blockers=[], labels=["debt"],
                                    title="Separate finding", body="One verifiable result", parent=12,
                                    milestone="MVP", tasks=1)
        self.finding = "d" * 64

    def test_repeated_finding_returns_its_existing_requirement_with_independent_placement(self):
        existing = {"number": 52, "reuse": True}
        result = subprocess.CompletedProcess([], 0, json.dumps(existing), "")
        with patch.object(subprocess, "run", return_value=result) as broker:
            receipt = self.writer["broker_debt"](self.spec, None, self.finding)
        self.assertEqual(receipt, existing)
        args, options = broker.call_args
        self.assertEqual(past_interpreter(args[0])[1], "create-debt")
        self.assertEqual(json.loads(options["input"]), {
            "finding": self.finding,
            "proposal": {"title": self.spec.title, "body": self.spec.body, "feature": 12,
                         "milestone": "MVP", "labels": ["debt"], "tasks": 1, "iteration": None}})

    def test_incidental_finding_cannot_block_the_issue_under_review(self):
        self.spec.blockers = [413]
        with patch.object(subprocess, "run") as broker, self.assertRaises(self.writer["Refusal"]):
            self.writer["broker_debt"](self.spec, None, self.finding)
        broker.assert_not_called()

    def test_filing_requires_readback_of_a_real_requirement_number(self):
        result = subprocess.CompletedProcess([], 0, '{"number":true,"reuse":false}', "")
        with patch.object(subprocess, "run", return_value=result):
            with self.assertRaisesRegex(self.writer["set_status"].Failure, "receipt"):
                self.writer["broker_requirement"](self.spec, None, self.finding, "create-debt")
