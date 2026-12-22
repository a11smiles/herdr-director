"""The process never replies to or resolves a review thread on its own because it looks like one already answered."""
import json
import unittest
from unittest.mock import patch

from kit.runtime import gate_findings
from kit.runtime.plans import save_bytes
from test_comment_rounds import BINDING, CommentRoundFixture, HEAD

MEASURED, RESULT = "d" * 40, "b" * 40
TEXT = "Use fresh runners."
WHY = "not an issue - the criteria name no runner isolation"


class RestatedGoesToTheDeveloperTests(CommentRoundFixture):
    def test_the_same_author_words_and_line_on_an_unchanged_file_is_still_sent_to_the_developer_and_never_resolved_by_the_process(self):
        digest = save_bytes(self.storage, json.dumps(dict(gate="threads", pr=7, head=MEASURED, checks=[], numbered=True, threads=[
            dict(thread="T1", path="w.yml", line=39, body=TEXT, author="a-person", side="RIGHT", number=1)])).encode())
        self.turn("round1", gateEvidence=digest, head=RESULT, answersOnly={"1": WHY})
        self.state["actions"]["round1"]["inputHead"] = MEASURED
        evidence = save_bytes(self.storage, json.dumps(dict(pull=dict(unresolved=[dict(thread="T9", path="w.yml", line=39)]))).encode())
        wrote = []
        with patch("kit.runtime.tracker.query", lambda args: dict(status="ahead", files=[])), \
                patch("kit.runtime.stop_rulings.close_comment", lambda *a, **k: wrote.append(a) or True):
            changes = gate_findings.route(
                BINDING, self.state, 1, self.storage, dict(failed=["threads"], head=HEAD, evidence=evidence),
                comments=lambda binding, rows: [dict(thread="T9", path="w.yml", line=39, author="a-person", body=TEXT,
                                                     side="RIGHT", outdated=False)])
        self.assertEqual(wrote, [])
        self.assertEqual(changes["stage"], "development")


if __name__ == "__main__":
    unittest.main()
