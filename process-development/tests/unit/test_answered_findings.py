"""The security review is given what the Task answered with a reason, with the head each line number was measured on."""
import json
import unittest

from kit.runtime import reviewer_launch
from kit.runtime.plans import save_bytes
from test_comment_rounds import BINDING, CommentRoundFixture

MEASURED, RESULT = "d" * 40, "b" * 40
WHY = "not an issue - the criteria name no runner isolation"


class AnsweredFindingsTests(CommentRoundFixture):
    def answered(self, answer=WHY):
        digest = save_bytes(self.storage, json.dumps(dict(gate="threads", pr=7, head=MEASURED, checks=[], numbered=True, threads=[
            dict(thread="T1", path="w.yml", line=39, body="Use fresh runners.", author="x", number=1)])).encode())
        self.turn("round1", gateEvidence=digest, head=RESULT, answersOnly={"1": answer})
        self.state["actions"]["round1"]["inputHead"] = MEASURED

    def test_each_answered_point_names_the_head_its_line_number_was_measured_on(self):
        self.answered()
        found = reviewer_launch.answered_findings(BINDING, self.state, 1, self.storage)
        self.assertEqual([(row["path"], row["line"], row["measuredAt"], row["answer"]) for row in found],
                         [("w.yml", 39, MEASURED, WHY)])

    def test_a_point_answered_with_a_correction_is_not_listed(self):
        self.answered("corrected - guarded")
        self.assertEqual(reviewer_launch.answered_findings(BINDING, self.state, 1, self.storage), [])

    def test_the_brief_does_not_claim_the_line_numbers_are_the_reviewed_heads(self):
        import inspect
        self.assertIn("(not a line of the head you review)", reviewer_launch.ANSWERED_NOTE)
        self.assertIn("brief += ANSWERED_NOTE", inspect.getsource(reviewer_launch.run_task_security))


if __name__ == "__main__":
    unittest.main()
