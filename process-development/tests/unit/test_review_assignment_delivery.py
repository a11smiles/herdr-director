import unittest
from unittest.mock import Mock

from kit.runtime.adjudication import deliver_review_assignment
from test_effects import MemoryStore


class ReviewAssignmentDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore()
        self.store.state.update(owner={"machine": "host", "terminal": "t1"},
                                directorLaunch={"id": "launch", "state": "launched"},
                                tasks={"7": {"stage": "owner-decision"}},
                                stages={"7/plan": ["receipt"]},
                                reviewAssignments={"receipt": {"issue": 7, "stage": "plan"}})
        self.sender = Mock(return_value=Mock(returncode=0))
        self.locate = Mock(return_value="t1")

    def deliver(self):
        deliver_review_assignment({"machine": "host", "worktree": "/project"}, self.store, "receipt",
                                  clock=lambda: 42, send=self.sender, locate=self.locate)

    def test_replaying_a_review_assignment_sends_only_start_once_to_its_director(self):
        self.deliver()
        self.deliver()
        self.sender.assert_called_once_with(["hc", "send", "t1", "start"], capture_output=True, timeout=15)
        self.assertEqual(self.store.state["reviewAssignments"]["receipt"]["delivery"]["state"], "sent")

    def test_a_replaced_terminal_cannot_receive_the_previous_owners_review_assignment(self):
        self.locate.return_value = "replacement"
        self.deliver()
        self.sender.assert_not_called()
        self.assertNotIn("delivery", self.store.state["reviewAssignments"]["receipt"])

    def test_an_uncertain_send_is_retained_across_replay_without_duplicate_delivery(self):
        self.sender.side_effect = OSError("transport interrupted")
        self.deliver()
        self.deliver()
        self.assertEqual(self.sender.call_count, 1)
        self.assertEqual(self.store.state["reviewAssignments"]["receipt"]["delivery"]["state"],
                         "delivery-unconfirmed")
