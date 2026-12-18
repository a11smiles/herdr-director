import unittest
from unittest.mock import Mock

from kit.runtime.dispatch import Refused
from kit.runtime.journal import Conflict
from kit.runtime.task_create import complete_create, marked, observed
from test_effects import MemoryStore


class CompleteCreateTests(unittest.TestCase):
    def setUp(self):
        self.cfg = dict(machine="m")
        self.binding = dict(slug="r")
        self.store = MemoryStore()
        self.store.state["owner"] = dict(machine="m", terminal="t")
        self.record = dict(digest="d" * 64, token="t" * 48, author=5)
        self.store.state["pendingTaskCreates"] = {"9": self.record}

    def run_complete(self, observe):
        return complete_create(self.cfg, self.store, self.binding, 9, lambda: True, observe)

    def test_hosted_readback_settles_the_pending_creation_into_a_created_task_receipt(self):
        self.assertEqual(self.run_complete(lambda *_: 31), dict(number=31, token=self.record["token"], parent=9))
        self.assertEqual(self.store.state["createdTasks"][self.record["digest"]]["author"], 5)
        self.assertFalse(self.store.state["pendingTaskCreates"])
        self.assertIsNone(self.run_complete(Mock(side_effect=AssertionError("nothing pending"))))

    def test_missing_readback_keeps_the_reservation_and_endless_journal_contention_is_reported(self):
        with self.assertRaisesRegex(Refused, "awaits hosted readback"):
            self.run_complete(lambda *_: None)
        self.assertIn("9", self.store.state["pendingTaskCreates"])
        attempts = []
        def contended(tip, state):
            attempts.append(tip)
            raise Conflict()
        self.store.append = contended
        with self.assertRaisesRegex(Conflict, "journal reconciliation"):
            self.run_complete(lambda *_: 31)
        self.assertEqual(len(attempts), 12)
        self.assertIn("9", self.store.state["pendingTaskCreates"])

    def test_two_hosted_tasks_carrying_the_same_marker_are_an_ambiguous_receipt(self):
        row = lambda n: dict(number=n, type=dict(name="Task"), user=dict(id=5), body=marked("x", "t" * 48))
        read = Mock(return_value=[[row(1), row(2)]])
        with self.assertRaisesRegex(Refused, "ambiguous hosted Task creation receipt"):
            observed(self.binding, 9, self.record, read)
        self.assertIsNone(observed(self.binding, 9, self.record, Mock(return_value=[[]])))


class WaitingLineTests(unittest.TestCase):
    def test_a_waiting_line_is_said_when_it_changes_and_again_only_after_a_quarter_of_an_hour(self):
        from kit.runtime.task_create import overdue, say_changed
        said, seen, now = [], {}, [0]
        say = lambda text: say_changed("k", text, out=said.append, clock=lambda: now[0], said=seen)
        self.assertTrue(say("waits"))
        now[0] = 899
        self.assertFalse(say("waits"))
        self.assertTrue(say("waits for another reason"))
        now[0] = 1800
        self.assertTrue(say("waits for another reason"))
        self.assertEqual(said, ["waits", "waits for another reason", "waits for another reason"])
        # a reservation with no recorded send time has already waited
        self.assertTrue(overdue(dict(token="t"), 10**9))
        self.assertFalse(overdue(dict(sentAt=100), 399))
        self.assertTrue(overdue(dict(sentAt=100), 400))


if __name__ == "__main__":
    unittest.main()
