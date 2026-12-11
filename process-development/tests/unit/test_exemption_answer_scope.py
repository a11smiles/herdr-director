from pathlib import Path
import runpy
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from kit.runtime import exemptions


class ExemptionAnswerScopeTests(unittest.TestCase):
    def setUp(self):
        tool = Path(exemptions.__file__).resolve().parents[1] / "scripts" / "record_exemption.py"
        with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules):
            self.writer = runpy.run_path(str(tool))
        self.url = "https://github.com/example/project/issues/12#issuecomment-42"
        stamp = "2026-12-09T15:30:00Z"
        self.answer = dict(url=self.url, author={"login": "owner"}, createdAt=stamp, updatedAt=stamp,
                           body="approved:\nfirst line")
        question = SimpleNamespace(kind="Question", repository="example/project",
                                   title="Q-7-exemption: approve delivery-check lines on PR #9 (1234abcd)",
                                   body="Requested lines\n```\nfirst line\nsecond line\n```",
                                   comments=[self.answer], last_edited=None)
        self.enter(patch.object(self.writer["set_status"], "REPOSITORY", question.repository))
        self.enter(patch.object(self.writer["delivery_check"], "read_question", return_value=question))

    def enter(self, context):
        self.addCleanup(context.stop)
        return context.start()

    def check_answer(self, line):
        return self.writer["answer_refusal"](9, 7, "owner", "approved:", "received by 10:30:00 EST",
                                             self.url, [line])

    def test_an_owner_can_approve_one_requested_line_without_approving_the_others(self):
        self.assertIsNone(self.check_answer("first line"))
        self.assertEqual(self.check_answer("second line"), "line not approved: second line")

    def test_another_commenter_cannot_record_the_owners_approval(self):
        self.answer["author"] = {"login": "reviewer"}
        self.assertEqual(self.check_answer("first line"), "not by owner")

    def test_an_edited_answer_cannot_authorize_an_exemption(self):
        self.answer["updatedAt"] = "2026-12-09T15:31:00Z"
        self.assertIn("answer was edited", self.check_answer("first line"))
