import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from kit.runtime.dispatch import Refused
from kit.runtime.train_tracker import TrainTracker


class TrainDependencyInventoryTests(unittest.TestCase):
    def setUp(self):
        self.tracker = TrainTracker(Mock(config=SimpleNamespace(ready="Ready", merged="Merged", done="Done")),
                                    "project", {"name": "Status"})

    @staticmethod
    def page(items, total, cursor=None):
        return {"node": {"id": "source", "blocking": {
            "nodes": [{"id": item} for item in items], "totalCount": total,
            "pageInfo": {"hasNextPage": cursor is not None, "endCursor": cursor}}}}

    def test_all_dependents_are_returned_in_the_order_reported_across_pages(self):
        self.tracker.request = Mock(side_effect=[self.page(["first"], 2, "next"), self.page(["second"], 2)])
        self.assertEqual(self.tracker.dependents("source"), ["first", "second"])
        self.assertEqual(self.tracker.request.call_args.kwargs, {"id": "source", "cursor": "next"})

    def test_a_duplicate_dependent_invalidates_the_inventory(self):
        self.tracker.request = Mock(side_effect=[self.page(["first"], 2, "next"), self.page(["first"], 2)])
        with self.assertRaisesRegex(Refused, "incomplete rollup issue inventory"):
            self.tracker.dependents("source")

    def test_an_inventory_that_changes_size_between_pages_is_refused(self):
        self.tracker.request = Mock(side_effect=[self.page(["first"], 2, "next"), self.page(["second"], 3)])
        with self.assertRaisesRegex(Refused, "inventory changed"):
            self.tracker.dependents("source")
