import unittest
from unittest.mock import patch

from kit.runtime.dispatch import Refused
from kit.runtime.reviewer_launch import send_reviewer
from test_effects import MemoryStore


class ReviewDispatchOwnershipTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore()
        self.store.state["owner"] = dict(machine="local", terminal="t1")
        self.action = dict(id="receipt", epoch=1, status="reserved")
        self.store.state["actions"]["receipt"] = self.action

    def send(self):
        send_reviewer(dict(machine="local"), self.store, lambda: True, {}, "a" * 40,
                      {}, [], {}, self.action, writable=False)

    def test_handoff_to_another_machine_refuses_the_old_brokers_review_before_checkout(self):
        self.store.state["owner"] = dict(machine="successor", terminal="t2")
        with patch("kit.runtime.reviewer_launch.checkout") as checkout, self.assertRaises(Refused):
            self.send()
        checkout.assert_not_called()

    def test_retry_after_launch_cannot_create_another_checkout_for_the_same_review(self):
        self.action["status"] = "launched"
        self.action["terminal"] = "t3"
        with patch("kit.runtime.reviewer_launch.checkout") as checkout, self.assertRaises(Refused):
            self.send()
        checkout.assert_not_called()
        self.assertEqual(self.store.state["actions"]["receipt"]["terminal"], "t3")
