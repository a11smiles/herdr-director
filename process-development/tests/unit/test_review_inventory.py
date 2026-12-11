from contextlib import nullcontext
import json
from subprocess import CompletedProcess
import unittest
from unittest.mock import patch

from kit.runtime.dispatch import Refused
from kit.runtime.job_cli import review_inventory


class ScheduledReviewInventoryTests(unittest.TestCase):
    def read(self, issues, summary, exit_code=0):
        reply = CompletedProcess([], exit_code, json.dumps({"items": issues, "summary": summary}))
        with patch("kit.runtime.job_cli.review_checkout", return_value=nullcontext({"root": "/project"})), \
                patch("kit.runtime.job_cli.subprocess.run", return_value=reply):
            return review_inventory({"slug": "org/project"})

    def test_review_queue_keeps_the_reason_for_a_missing_pr_and_the_number_left_to_scan(self):
        row = dict(issue=7, pr=None, reason="no closing pull request")
        self.assertEqual(self.read([row], dict(items=1, left=2), 2),
                         dict(scanned=1, left=2, items=[row]))

    def test_inconsistent_queue_total_prevents_scheduling_an_incomplete_review_inventory(self):
        with self.assertRaisesRegex(Refused, "invalid review queue summary"):
            self.read([], dict(items=1, left=0))

    def test_review_requires_an_identifiable_revision_before_assigning_a_worker(self):
        with self.assertRaisesRegex(Refused, "invalid PR identity"):
            self.read([dict(issue=7, pr=19, head="main")], dict(items=1, left=0))
