from contextlib import nullcontext
import unittest
from unittest.mock import Mock, patch

from kit.runtime import reviewer_launch
from kit.runtime.pull_review import ReviewEvidenceChanged


class TrainReviewDispatchTests(unittest.TestCase):
    def setUp(self):
        self.binding = {"slug": "example/project"}
        self.source = {"root": "/isolated-checkout"}
        self.head = "a" * 40
        self.git = self.enter_patch("git", side_effect=["", self.head])
        self.enter_patch("review_checkout", return_value=nullcontext(self.source))
        self.fresh = Mock()
        self.delivery = self.enter_patch("deliver")
        self.sender = self.enter_patch("send_reviewer")

    def enter_patch(self, name, **options):
        context = patch.object(reviewer_launch, name, **options)
        self.addCleanup(context.stop)
        return context.start()

    def dispatch(self):
        spec = {"harness": "codex", "role": "security", "model": "assigned-model"}
        return reviewer_launch.deliver_train_review(
            {}, Mock(), Mock(), Mock(), self.binding, (19, "security", "receipt", 7),
            Mock(), spec, "inspect the assigned PR", {}, self.head, self.fresh, pr=31)

    def test_the_worker_reviews_the_verified_pr_ref_in_a_read_only_checkout(self):
        action = {"id": "assigned-action"}
        self.delivery.side_effect = lambda *args, **options: args[-1](action)
        self.dispatch()
        self.assertEqual(self.git.call_args_list[0].args[-1], "refs/pull/31/head")
        self.fresh.assert_called_once_with()
        self.assertEqual(self.sender.call_args.args[3:5], (self.source, self.head))
        self.assertEqual(self.sender.call_args.args[-1], action)
        self.assertEqual(self.sender.call_args.kwargs, {"writable": False})

    def test_a_changed_pr_head_prevents_worker_reservation(self):
        self.git.side_effect = ["", "b" * 40]
        with self.assertRaisesRegex(ReviewEvidenceChanged, "head advanced"):
            self.dispatch()
        self.delivery.assert_not_called()
        self.sender.assert_not_called()

    def test_changed_hosted_evidence_after_checkout_prevents_delivery(self):
        self.fresh.side_effect = ReviewEvidenceChanged("description changed")
        with self.assertRaisesRegex(ReviewEvidenceChanged, "description changed"):
            self.dispatch()
        self.delivery.assert_not_called()
        self.sender.assert_not_called()
