"""The review slots as the on-demand request reads them: a slot with a reviewer still out is never closed, a slot that only
waits does not hold up another Task's review, a worker that is gone frees its slot, and every refusal is said."""
import unittest
from unittest.mock import Mock, patch

from kit.runtime.scheduled_review import ScheduledReview
from test_effects import MemoryStore
from test_review_on_demand import JOB, Inline
from test_review_slot_progress import H345, row, stale_journal


class ReviewerOutTests(unittest.TestCase):
    """A slot whose reviewer is out (launched, not settled) is the only place its verdict can be published."""

    def setUp(self):
        self.db = MemoryStore()
        stale_journal(self.db, slots=[])
        self.slot = f"o/r/{JOB}/2026-12-22T11:30:00+00:00"
        # The same head, its inputs measured anew: the earlier runs do not cover it, so the slot launches a reviewer.
        new = dict(next="review-evidence", pr=836, head=H345, evidence="f" * 8, inputs="j" * 8)
        self.db.state.setdefault("jobs", {})[self.slot] = dict(job=JOB, slot=self.slot, state="reserved", epoch=1, inventory="x", scanned=1,
                                                left=0, issues=[345], candidates=[row(345, 836, H345)],
                                                preparations={"345": new}, verdicts={})
        self.launched = []
        patcher = patch("builtins.print", lambda *words, **_: None)
        patcher.start()
        self.addCleanup(patcher.stop)
        with patch("kit.runtime.scheduled_review.ThreadPoolExecutor", return_value=Inline()):
            self.job = ScheduledReview(dict(machine="host", worktree="/nowhere", witness="/nowhere/w"), self.db, lambda: True,
                                       launch=self.launch, publish=Mock(return_value=True))
        self.job.collect = Mock(return_value=[])
        self.job.prepare_row = Mock(return_value=False)

    def launch(self, slot, row_, prepared, cause):
        self.db.state["actions"]["live"] = dict(id="live", issue=345, stage="delivery-review", head=H345, status="launched",
                                                cause=cause, slot=slot)
        self.db.state["stages"]["345/delivery-review"].append("live")
        self.db.tip += 1
        self.launched.append(slot)
        return True

    def passes(self, count):
        for _ in range(count):
            self.job.advance(Mock(), Mock())

    def test_a_slot_whose_reviewer_is_launched_for_a_stopped_task_stays_open_until_the_reviewer_settles(self):
        self.passes(4)
        self.assertEqual(self.launched, [self.slot])
        self.assertEqual(self.db.state["jobs"][self.slot]["state"], "reserved")
        self.db.state["actions"]["live"]["status"] = "settled"
        self.passes(2)
        self.assertEqual(self.db.state["jobs"][self.slot]["state"], "complete")
        self.assertEqual(self.launched, [self.slot])


if __name__ == "__main__":
    unittest.main()
