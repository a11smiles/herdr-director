import unittest

from kit.runtime.director import archive_stopped_jobs


class PromotionSlotSurvivesDirectorRelaunch(unittest.TestCase):
    def test_unfinished_promotion_slot_is_not_archived_by_a_relaunch(self):
        """A Director relaunch after a promotion slot opened must not drop the slot: the successor window starts after the
        slot instant, so an archived slot is never collected again and its train waits for the next slot, 12 hours later
        (live: stoppedJobs holds train-promotion/2026-12-09T06:30)."""
        slot = "a11smiles/glory/train-promotion/2026-12-21T06:30:00+00:00"
        state = {"actions": {}, "jobs": {slot: {"job": "train-promotion", "slot": slot, "state": "reserved", "epoch": 11}}}
        archive_stopped_jobs(state)
        self.assertIn(slot, state["jobs"])


if __name__ == "__main__":
    unittest.main()
