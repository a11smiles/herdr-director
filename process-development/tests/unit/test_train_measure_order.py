import unittest
from unittest.mock import Mock, patch

from kit.runtime import train_cleanup, train_measure
from kit.runtime.train_candidates import train_inventory
import test_train_candidates

BINDING = dict(slug="o/r", branch="main", project=dict(train=dict(promotions=["07:00"], timezone="UTC")))


class Order(unittest.TestCase):
    pull, task = test_train_candidates.TrainCandidateTests.pull, test_train_candidates.TrainCandidateTests.task

    def setUp(self):
        self.addCleanup(setattr, train_measure, "FIRST", frozenset())

    def measured_order(self, first):
        train_measure.FIRST = frozenset(first)
        pulls = [self.pull(n) for n in (5, 9, 3)]
        nodes = [self.task(i, [pr], ["Ready at " + pr["headRefOid"]]) for i, pr in enumerate(pulls, 1)]
        board = dict(items=[dict(issue=n["number"], node=n["id"]) for n in nodes], project="P", status="Ready")
        seen = []
        with patch("kit.runtime.train_candidates.status_queue", return_value=board), \
                patch("kit.runtime.hosted_validator.unverifiable", return_value={}):
            train_inventory(dict(slug="o/r", branch="main"), "Ready", read=Mock(side_effect=[dict(data=dict(nodes=nodes))]),
                            comments=lambda b, pr, read: 0, on_trains=lambda b, prs, read: {},
                            metadata=lambda binding, rows: seen.extend(number for number, _ in rows) or {})
        return seen

    def test_the_members_of_the_draft_train_are_handed_to_the_measurement_before_the_other_candidates(self):
        self.assertEqual(self.measured_order(()), [5, 9, 3])
        self.assertEqual(self.measured_order({3}), [3, 5, 9])
        self.assertEqual(self.measured_order({9, 3}), [9, 3, 5])


class SlotMembers(unittest.TestCase):
    def test_the_slot_members_are_those_of_its_open_draft_train_and_a_failed_read_names_none(self):
        slot = "o/r/train-build/2026-12-21T06:00:00+00:00"
        with patch.object(train_cleanup, "build_branch", return_value="train/b"), \
                patch.object(train_cleanup, "open_trains", return_value=[
                    dict(headRefName="train/b", isDraft=True, body="r"), dict(headRefName="train/c", isDraft=True, body="r")]), \
                patch.object(train_cleanup, "members", return_value=[4, 8]):
            self.assertEqual(train_cleanup.slot_members(BINDING, slot), frozenset({4, 8}))
        with patch.object(train_cleanup, "build_branch", return_value="train/b"), \
                patch.object(train_cleanup, "open_trains", return_value=[]):
            self.assertEqual(train_cleanup.slot_members(BINDING, slot), frozenset())
        with patch.object(train_cleanup, "build_branch", return_value="train/b"), \
                patch.object(train_cleanup, "open_trains", side_effect=OSError):
            self.assertEqual(train_cleanup.slot_members(BINDING, slot), frozenset())


class Wiring(unittest.TestCase):
    def test_a_build_names_its_draft_trains_members_while_it_loads_and_forgets_them_after(self):
        from kit.runtime import job_cli
        seen = []
        def deliver(store, machine, epoch, job, slot, load, lock=None):
            with patch.object(job_cli, "train_queue", side_effect=lambda *a, **k: seen.append(train_measure.FIRST) or dict(items=[])), \
                    patch("kit.runtime.train_slots.build_deferral", return_value=None):
                load()
            return dict(state="complete")
        with patch.object(job_cli, "collect_delivery_queue", deliver), \
                patch.object(train_cleanup, "slot_members", return_value=frozenset({7})):
            job_cli.collect_job(dict(machine="m", witness="/w/x"), "store", dict(epoch=1), dict(slug="o/r"), "train-build",
                                "o/r/train-build/s", None, read_queue=Mock(), read_reviews=None, read_questions=None,
                                read_progress=None, observe=None)
        self.assertEqual(seen, [frozenset({7})])
        self.assertEqual(train_measure.FIRST, frozenset())
