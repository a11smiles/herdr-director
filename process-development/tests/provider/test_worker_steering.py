"""Deliver a second Herdr message after each native worker signs its acknowledgment."""
import unittest
from tests.integration import test_worker_checkout


class HostedSteeringTests(unittest.TestCase):
    def test_existing_worker_accepts_the_followup_and_signs_its_result(self):
        for harness in ("claude","codex","copilot"):
            with self.subTest(harness=harness):
                test_worker_checkout.WorkerCheckoutTests().exercise_checkout(hosted_review=harness)
