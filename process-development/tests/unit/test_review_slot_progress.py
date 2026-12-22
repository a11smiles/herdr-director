"""A review slot none of whose remaining candidates can progress is closed with the reason, so slots do not stay reserved
for ever (the shape of the live journal: three stale slots, one candidate stopped for the Governor, one already judged)."""
import unittest
from unittest.mock import Mock, patch

from kit.runtime.delivery_review import review_cause
from kit.runtime.scheduled_review import ScheduledReview
from test_effects import MemoryStore
from test_review_on_demand import Inline, JOB

H345, H483 = "2" * 40, "4" * 40
SLOTS = [f"o/r/{JOB}/2026-12-22T{hour}+00:00" for hour in ("10:00:00", "10:30:00", "11:00:00")]


def prepared(pr, head):
    return dict(next="review-evidence", pr=pr, head=head, evidence="e" * 8, inputs="i" * 8)


def row(issue, pr, head):
    return dict(issue=issue, pr=pr, head=head, mode="unchanged", last=None, lastVerdict=None, findingsCount=0, legacy=False,
                merges=[], claim="free")


def stale_journal(db, slots=SLOTS):
    """Task 345 is stopped for the Governor on its delivery review (admitted three times over); 483 was judged."""
    state = db.state
    state.update(project="o/r", owner=dict(machine="host", terminal="t1"))
    state["tasks"] = {
        "345": dict(stage="owner-decision", active=None, publication=dict(pr=836, head=H345),
                    ownerDecision=dict(governor="stop", stage="delivery-review", head=H345)),
        "483": dict(stage="development", active=None, publication=dict(pr=915, head=H483))}
    for issue, pr, head in ((345, 836, H345), (483, 915, H483)):
        name = f"run{issue}"
        state["actions"][name] = dict(id=name, issue=issue, stage="delivery-review", head=head, status="settled",
                                      disposition="revision-required", cause=review_cause(prepared(pr, head)))
        state["stages"][f"{issue}/delivery-review"] = [name]
    for slot in slots:
        state.setdefault("jobs", {})[slot] = dict(job=JOB, slot=slot, state="reserved", epoch=1, inventory="x", scanned=2, left=0,
                                   issues=[345, 483], candidates=[row(345, 836, H345), row(483, 915, H483)],
                                   preparations={"345": prepared(836, H345), "483": prepared(915, H483)},
                                   verdicts={"483": dict(issue=483, pr=915, head=H483, status="Not Ready")})
    return state


class StuckSlotTests(unittest.TestCase):
    def setUp(self):
        self.db = MemoryStore()
        stale_journal(self.db)
        self.said = []
        patcher = patch("builtins.print", lambda *words, **_: self.said.append(" ".join(map(str, words))))
        patcher.start()
        self.addCleanup(patcher.stop)
        with patch("kit.runtime.scheduled_review.ThreadPoolExecutor", return_value=Inline()):
            self.job = ScheduledReview(dict(machine="host", worktree="/nowhere", witness="/nowhere/w"), self.db, lambda: True,
                                       launch=Mock(return_value=True), publish=Mock(return_value=True))
        self.job.collect = Mock(return_value=[])
        self.job.prepare_row = Mock(return_value=False)

    def settle(self):
        for _ in range(5):
            if not self.job.advance(Mock(), Mock()):
                break

    def test_slots_whose_only_remaining_candidate_is_stopped_for_the_governor_are_closed_with_the_reason(self):
        self.settle()
        for slot in SLOTS:
            record = self.db.state["jobs"][slot]
            self.assertEqual(record["state"], "complete", slot)
            self.assertIn("345", record["stuck"])
            self.assertIn("Governor", record["stuck"]["345"])
            self.assertNotIn("483", record["stuck"])
        self.job.launch.assert_not_called()

    def test_a_slot_with_a_candidate_that_can_still_progress_is_left_open(self):
        for slot in SLOTS:
            self.db.state["jobs"][slot]["preparations"].pop("345")      # its evidence is still to be prepared
        self.settle()
        self.assertTrue(all(self.db.state["jobs"][s]["state"] == "reserved" for s in SLOTS))

    def test_a_stopped_candidate_with_no_review_admitted_yet_is_not_stuck(self):
        self.db.state["stages"]["345/delivery-review"] = []
        self.settle()
        self.assertTrue(all(self.db.state["jobs"][s]["state"] == "reserved" for s in SLOTS))


if __name__ == "__main__":
    unittest.main()
