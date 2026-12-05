from dataclasses import replace
import unittest
from kit.runtime.delivery import (
    PullRequest,
    completion_gate,
    ready_queue,
    verified_merge,
)


class DeliveryTests(unittest.TestCase):
    def test_admission_filters_at_reviewed_head_and_orders_oldest_first(self):
        pr = PullRequest(
            3, 1, "a" * 40, "2026-01-03", "main", False, True, "Ready", "a" * 40, True
        )
        old = replace(pr, number=2, created="2026-01-02")
        rejected = [
            replace(pr, **kw)
            for kw in (
                {"head": "b" * 40},
                {"draft": True},
                {"open": False},
                {"base": "feature"},
                {"status": "Complete"},
                {"exemption_verified": False},
            )
        ]
        self.assertEqual(ready_queue([pr, *rejected, old], "main"), [old, pr])

    def test_pending_evidence_does_not_create_defect_or_pass(self):
        args = dict(
            threads=0,
            conflicts=False,
            metadata_valid=True,
            checks=["passed"],
            delivery_verified=True,
        )
        self.assertEqual(completion_gate(**args), "accepted")
        for key, value in [("checks", []), ("checks", ["pending"])]:
            self.assertEqual(completion_gate(**dict(args, **{key: value})), "pending")
        for key, value in [
            ("checks", ["failed"]),
            ("conflicts", True),
            ("threads", 1),
            ("metadata_valid", False),
            ("delivery_verified", False),
        ]:
            self.assertEqual(completion_gate(**dict(args, **{key: value})), "refused")

    def test_only_verified_ready_merge_can_set_merged(self):
        args = dict(
            recorded_head="f" * 40,
            host_head="f" * 40,
            ancestor=True,
            host_merged=True,
            prior_status="Ready",
        )
        self.assertTrue(verified_merge(**args))
        for key, value in [
            ("prior_status", "Done"),
            ("host_head", "b" * 40),
            ("ancestor", False),
            ("host_merged", False),
        ]:
            self.assertFalse(verified_merge(**dict(args, **{key: value})))
