import unittest

from kit.runtime.dispatch import Refused
from kit.runtime.scheduled_review import record_preparation
from test_effects import MemoryStore


class HourlyReviewPreparationTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore()
        self.store.state["owner"] = dict(machine="mac", terminal="director")
        self.slot = "r/completed-work-review/hour"
        self.store.state["jobs"] = {self.slot: dict(job="completed-work-review",
            state="reserved", inventory="inventory-1", candidates=[dict(issue=413)])}

    def test_stopped_director_cannot_commit_an_in_flight_preparation(self):
        self.store.state["owner"] = None
        with self.assertRaisesRegex(Refused, "ownership changed"):
            record_preparation(self.store, "mac", 1, self.slot, "inventory-1", 413, None)
        self.assertEqual(self.store.tip, 0)

    def test_changed_inventory_refuses_an_obsolete_preparation(self):
        with self.assertRaisesRegex(Refused, "inventory changed"):
            record_preparation(self.store, "mac", 1, self.slot, "previous-inventory", 413,
                               dict(next="superseded"))
        self.assertEqual(self.store.tip, 0)

    def test_late_completion_preserves_the_newer_preparation_on_the_same_inventory(self):
        current = dict(next="await-ci", checks="latest-checks")
        job = self.store.state["jobs"][self.slot]
        job["preparations"] = {"413": current}
        record_preparation(self.store, "mac", 1, self.slot, "inventory-1", 413,
                           dict(next="superseded"), previous=dict(next="review-evidence"))
        self.assertEqual(self.store.tip, 0)
        self.assertEqual(job["preparations"]["413"], current)
