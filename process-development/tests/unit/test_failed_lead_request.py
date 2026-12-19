"""A lead request the process itself fails on is answered as a refusal, so it never blocks the lead's queue."""
import contextlib
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from kit.runtime import issue_team
from kit.runtime.journal import Conflict


class FailedRequestTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.area = Path(scratch.name)
        (self.area / "outbox").mkdir()
        (self.area / "grant/team-replies").mkdir(parents=True)
        self.lead = dict(id="lead", issue=7, stage="issue-team", status="acknowledged", epoch=1, terminal="t2")
        self.channel = SimpleNamespace(cfg=dict(worktree="/w"), enabled=lambda: True)
        self.packet = dict(operation="dispatch-role", issue=7, role="security-reviewer", nonce="n1")
        self.stopped = []

    def serve(self, error):
        def member(*args):
            raise error
        (self.area / "outbox/request-n1").write_text("{}")
        log = io.StringIO()
        with patch("kit.runtime.director_channel.request_at", return_value=self.packet), \
                patch.object(issue_team, "member_request", side_effect=member), \
                patch.object(issue_team, "publish_grant_reply", create=True), \
                patch("kit.runtime.worker_receipts.publish_grant_reply", side_effect=lambda path, reply: path.write_text(json.dumps(reply))), \
                patch("kit.runtime.refused_handoff.stop_refused_dispatch", side_effect=lambda c, l, p, e: self.stopped.append(str(e))), \
                contextlib.redirect_stderr(log):
            issue_team.service_request(self.channel, self.area, {}, self.lead)
        return log.getvalue()

    def test_a_request_the_process_fails_on_is_answered_once_with_the_place_and_handed_to_the_stop(self):
        said = self.serve(KeyError("assessment"))
        reply = json.loads((self.area / "grant/team-replies/n1").read_text())
        self.assertEqual((reply["accepted"], reply["stop"]["issue"]), (False, 7))
        self.assertRegex(reply["stop"]["reason"], r"^the process failed on this request with KeyError 'assessment' at issue_team\.py:\d+ in \w+\. "
                                                  "Nothing in your request is wrong")
        self.assertFalse((self.area / "outbox/request-n1").exists(), "the queue behind it is free")
        self.assertFalse(issue_team.unanswered_request(self.area))
        self.assertRegex(said, r"Lead request of #7 \(dispatch-role security-reviewer\) answered as refused: the process failed on "
                               r"this request with KeyError 'assessment' at \S+ in \w+: 'assessment'\. This is a defect in the process")
        self.assertEqual(len(said.splitlines()), 1)
        self.assertRegex(self.stopped[0], "KeyError 'assessment' at")

    def test_an_error_that_may_pass_is_tried_again_before_it_is_answered(self):
        for error in (Conflict("journal moved"), subprocess.TimeoutExpired("gh", 5)):
            (self.area / "grant/team-replies/n1").unlink(missing_ok=True)
            for _ in range(issue_team.TRANSIENT_TRIES - 1):
                with self.assertRaises(type(error)):
                    self.serve(error)
                self.assertTrue(issue_team.unanswered_request(self.area))
            self.assertIn("answered as refused", self.serve(error))
            self.assertFalse(json.loads((self.area / "grant/team-replies/n1").read_text())["accepted"])
        self.assertEqual(self.channel.requestFailures, {})


if __name__ == "__main__":
    unittest.main()
