"""Scheduled slots are claimed once, retried on journal conflicts and report only the reporting hour."""
import unittest
from unittest.mock import Mock

from kit.runtime.dispatch import Refused
from kit.runtime.jobs import (collect_delivery_queue, collect_progress, finish_review_inventory,
                              finish_slot, start_slot)
from kit.runtime.journal import Conflict
from test_effects import MemoryStore
from test_effects_edges import ConflictingStore

NOW = 100000


class ProgressTests(unittest.TestCase):
    def test_the_hourly_report_clips_each_action_to_the_window_and_excludes_tracker_holds(self):
        store = MemoryStore()
        store.state.update(project="r", owner=dict(machine="m"), stages={}, stallWatch=dict(epoch=1, workers={"w": 1}))
        base = NOW - 3600
        store.state["actions"] = {
            "a": dict(issue=1, stage="plan", status="reserved", reservedAt=base - 500),
            "b": dict(issue=2, stage="dev", status="launched", reservedAt=base + 100, acknowledgedAt=base + 400,
                      rateHolds={"x": dict(observedAt=base + 500, releasedAt=base + 700), "y": dict(observedAt=base + 600)}),
            "c": dict(issue=3, stage="qa", status="settled", reservedAt=base - 900, acknowledgedAt=base - 800, settledAt=base + 50),
            "d": dict(issue=4, stage="qa", status="settled", reservedAt=base - 900, settledAt=base - 10),
            "e": dict(issue=5, stage="qa", status="settled", reservedAt=base, settledAt=None),
        }
        slot = "r/progress/h1"
        with self.assertRaisesRegex(Refused, "current project ownership"):
            collect_progress(store, "other", 1, slot, NOW, lambda: {})
        record = collect_progress(store, "m", 1, slot, NOW, lambda: {"open": 3})
        work = {row["receipt"]: row for row in record["report"]["work"]}
        self.assertEqual(sorted(work), ["a", "b", "c"])
        self.assertEqual((work["a"]["waitingForAcknowledgmentSeconds"], work["a"]["acknowledgedSeconds"]), (3600, None))
        self.assertEqual((work["b"]["waitingForAcknowledgmentSeconds"], work["b"]["acknowledgedSeconds"],
                          work["b"]["trackerWaitSeconds"]), (300, 3200, 3100))
        self.assertEqual(work["b"]["acknowledgedOutsideTrackerHoldSeconds"], 100)
        self.assertEqual(work["c"]["acknowledgedSeconds"], 50)
        self.assertEqual(record["report"]["stallObservations"], {"w": 1})
        self.assertEqual(record["report"]["tracker"], {"open": 3})
        again = collect_progress(store, "m", 1, slot, NOW, lambda: self.fail("reported twice"))
        self.assertEqual(again["receipt"], record["receipt"])
        busy = ConflictingStore(conflicts=50)
        busy.state.update(project="r", owner=dict(machine="m"), stages={}, actions={}, jobs={"r/progress/h2": dict(state="reserved")})
        with self.assertRaisesRegex(Conflict, "progress journal changed"):
            collect_progress(busy, "m", 1, "r/progress/h2", NOW, lambda: {})
        busy.conflicts = 1
        busy.state["stallWatch"] = dict(epoch=0, workers={"old": 1})
        self.assertEqual(collect_progress(busy, "m", 1, "r/progress/h2", NOW, lambda: {})["report"]["stallObservations"], {})


class SlotConflictTests(unittest.TestCase):
    def test_claims_and_completions_retry_conflicts_and_refuse_unknown_slots_and_exhaustion(self):
        store = ConflictingStore(conflicts=2)
        store.state["project"] = "r"
        slot = "r/build/s1"
        self.assertTrue(start_slot(store, 1, "build", slot, {"build"})[0])
        with self.assertRaisesRegex(Refused, "unknown slot"):
            finish_slot(store, 1, "r/build/none", "x")
        with self.assertRaisesRegex(Refused, "receipt required"):
            finish_slot(store, 1, slot, "")
        store.conflicts = 1
        finish_slot(store, 1, slot, "ok")
        self.assertEqual(store.state["jobs"][slot], dict(job="build", slot=slot, state="complete", epoch=1, receipt="ok"))
        store.conflicts = 50
        with self.assertRaisesRegex(Conflict, "scheduler journal busy"):
            start_slot(store, 1, "build", "r/build/s2", {"build"})
        store.state["jobs"][slot]["state"] = "reserved"
        with self.assertRaisesRegex(Conflict, "scheduler journal busy"):
            finish_slot(store, 1, slot, "ok")

    def test_review_inventory_completes_only_when_every_candidate_has_a_verdict_or_is_set_aside(self):
        job = dict(candidates=[dict(issue=1), dict(issue=2)], inventory="i", preparations={}, verdicts={"1": {}})
        finish_review_inventory(job)
        self.assertNotIn("state", job)
        job["preparations"] = {"2": dict(next="review-evidence")}
        finish_review_inventory(job)
        self.assertNotIn("state", job)
        for reason in ("superseded", "review-limit", "inspect-pr-link"):
            job["preparations"] = {"2": dict(next=reason)}
            job.pop("state", None)
            finish_review_inventory(job)
            self.assertEqual(job["state"], "complete")
        self.assertEqual(len(job["receipt"]), 64)


class DeliveryQueueTests(unittest.TestCase):
    def setUp(self):
        self.store = ConflictingStore()
        self.store.state.update(project="r", owner=dict(machine="m"))

    def collect(self, job, observed, slot=None):
        return collect_delivery_queue(self.store, "m", 1, job, slot or f"r/{job}/s1", Mock(return_value=observed))

    def test_each_queue_records_its_candidates_link_gaps_and_empty_results(self):
        with self.assertRaisesRegex(Refused, "does not consume an issue status queue"):
            collect_delivery_queue(self.store, "m", 1, "progress", "r/progress/s", Mock())
        for items in ([dict(issue=1), dict(issue=1)], [dict(issue="1")], [dict(issue=0)]):
            with self.subTest(items=items), self.assertRaisesRegex(Refused, "invalid delivery inventory"):
                self.collect("question-sweep", dict(scanned=1, items=items), "r/question-sweep/bad")
        self.store.state["missingReviewLinks"] = {"9": dict(issue=9), "2": dict(issue=2)}
        rows = [dict(issue=1, pr=None, reason="no link"), dict(issue=2, pr=7)]
        review = self.collect("completed-work-review", dict(scanned=2, items=rows, left=3))
        self.assertEqual((review["left"], review["state"]), (3, "reserved"))
        self.assertEqual(sorted(self.store.state["missingReviewLinks"]), ["1", "9"])
        self.assertEqual(self.store.state["missingReviewLinks"]["1"]["next"], "inspect-pr-link")
        self.assertEqual(self.store.state["reviewLinkInventory"], "r/completed-work-review/s1")
        self.collect("completed-work-review", dict(scanned=1, items=[]), "r/completed-work-review/s0")
        self.assertEqual(self.store.state["reviewLinkInventory"], "r/completed-work-review/s1")
        self.collect("completed-work-review", dict(scanned=1, items=[dict(issue=3, pr=None, reason="x")]), "r/completed-work-review/s2")
        self.assertEqual(sorted(self.store.state["missingReviewLinks"]), ["3"])
        sweep = self.collect("question-sweep", dict(scanned=1, items=[]))
        self.assertEqual((sweep["state"], sweep["result"], sweep["decisions"]), ("complete", "no-answered-questions", {}))
        busy = self.collect("question-sweep", dict(scanned=1, items=[dict(issue=4)]), "r/question-sweep/s9")
        self.assertEqual((busy["state"], busy["decisions"]), ("reserved", {}))
        build = self.collect("train-build", dict(scanned=1, items=[dict(issue=4)], candidates=[], excluded=[1]))
        self.assertEqual((build["state"], build["result"], build["excluded"]), ("complete", "empty-train", [1]))
        self.store.conflicts = 1
        listed = self.collect("train-build", dict(scanned=1, items=[dict(issue=5)], candidates=[dict(issue=5)], excluded=[]), "r/train-build/s2")
        self.assertEqual((listed["state"], listed["candidates"]), ("reserved", [dict(issue=5)]))
        self.store.conflicts = 50
        self.store.state["jobs"]["r/train-build/s3"] = dict(job="train-build", slot="r/train-build/s3", state="reserved", epoch=1)
        with self.assertRaisesRegex(Conflict, "inventory busy"):
            self.collect("train-build", dict(scanned=1, items=[dict(issue=6)]), "r/train-build/s3")


if __name__ == "__main__":
    unittest.main()
