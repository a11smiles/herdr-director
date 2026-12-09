import copy
import unittest

from kit.runtime.director import archive_stopped_jobs


class StoppedScheduleTests(unittest.TestCase):
    def test_replacement_keeps_the_job_required_to_settle_each_inherited_coach(self):
        for stage in ("coaching", "coaching-qa", "coaching-metadata", "security"):
            with self.subTest(stage=stage):
                assignment = ({"cause": "security/signed-evidence", "slot": "active-slot"}
                              if stage == "security" else {"cause": "active-slot"})
                state = {"epoch": 2, "actions": {"worker": {
                    "epoch": 2, "stage": stage, "status": "acknowledged", **assignment}},
                    "jobs": {"active-slot": {"state": "reserved"}, "old-slot": {"state": "reserved"}}}
                archive_stopped_jobs(state)
                archive_stopped_jobs(state)
                self.assertEqual(set(state["jobs"]), {"active-slot"})
                self.assertEqual(set(state["stoppedJobs"]), {"old-slot"})

    def test_a_replacement_director_keeps_prior_job_evidence_without_resuming_an_unfinished_slot(self):
        promotion = {"job": "train-promotion", "state": "reserved", "assessment": "signed-report"}
        review = {"job": "review-repair", "state": "reserved", "issue": 413}
        complete = {"job": "progress", "state": "complete"}
        state = {"jobs": {"promotion": promotion, "review": review, "progress": complete},
                 "stoppedJobs": {"previous": {"job": "train-build", "state": "reserved"}}}
        expected = copy.deepcopy(state)
        for slot in ("promotion", "review"):
            expected["stoppedJobs"][slot] = expected["jobs"].pop(slot)
        archive_stopped_jobs(state)
        self.assertEqual(state, expected)
        archive_stopped_jobs(state)
        self.assertEqual(state, expected)
