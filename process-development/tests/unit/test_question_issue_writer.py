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


class QuestionIssueWriterTests(unittest.TestCase):
    def setUp(self):
        scripts = Path(settings.__file__).resolve().parents[1] / "scripts"
        with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules):
            self.writer = runpy.run_path(str(scripts / "new_issue.py"))
        self.spec = SimpleNamespace(kind="Question", status="Asked", blockers=[], labels=["product"],
                                    title="Choose a destination", body="Which destination?", parent=12,
                                    milestone="MVP")
        self.question = "test-question"

    def test_product_choice_is_filed_under_its_parent_with_the_answer_receipt(self):
        receipt = {"number": 712, "token": "c" * 48}
        with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, json.dumps(receipt))) as broker:
            self.assertEqual(self.writer["broker_question"](self.spec, self.question), receipt)
        args, options = broker.call_args
        self.assertEqual(past_interpreter(args[0])[1], "create-question")
        self.assertEqual(json.loads(options["input"]), {"question": self.question, "proposal": {
            "title": self.spec.title, "body": self.spec.body, "parent": 12, "milestone": "MVP", "labels": ["product"]}})

    def test_product_question_cannot_introduce_a_blocker_through_the_writer(self):
        self.spec.blockers = [413]
        with patch.object(subprocess, "run") as broker, self.assertRaises(self.writer["Refusal"]):
            self.writer["broker_question"](self.spec, self.question)
        broker.assert_not_called()

    def test_broker_readback_without_an_answer_token_reports_a_filing_failure(self):
        result = subprocess.CompletedProcess([], 0, '{"number":712,"token":null}')
        with patch.object(subprocess, "run", return_value=result):
            with self.assertRaisesRegex(self.writer["set_status"].Failure, "Question creation receipt"):
                self.writer["broker_question"](self.spec, self.question)
