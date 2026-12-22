"""Evidence prepared for a delivery review carries the section "Measured by the process at this head", built fresh for the
exact head from the very packet it is stored with: for a Task finished before this kit, a registered Task and an adopted
pull request alike, with no replay of any record written at Complete."""
import json
import unittest
from unittest.mock import Mock, patch

from kit.runtime.measured_facts import SECTION
from kit.runtime.plans import read_plan
from kit.runtime.pull_review import review_inputs
from test_measured_fresh import HEAD, packet_of, rows_of
from test_scheduled_review import ScheduledReviewTests

PASSED = dict(result="passed", evidence="the delivery check printed its pass line for this head")


class PreparedSectionTests(unittest.TestCase):
    def setUp(self):
        self.base = ScheduledReviewTests("test_resume_reuses_private_historical_and_current_evidence_without_a_new_turn")
        self.base.setUp()
        self.addCleanup(self.base.doCleanups)

    def prepared(self, packet, **holder):
        """The packet stored for Task 19's review, after one preparation pass over `holder` (the Task's, or the adopted PR's, record)."""
        db = self.base.db
        key = "tasks" if holder.pop("registered", True) else "migrationInventory"
        db.state[key] = {"19": dict(holder)}
        with patch("kit.runtime.pull_review.review_delivery_check", return_value=PASSED):
            self.base.job.advance(Mock(return_value=packet))
        saved = db.state["jobs"][self.base.slot]["preparations"]["19"]
        return json.loads(read_plan(self.base.archive, saved["evidence"])), saved

    def test_a_task_finished_on_the_installed_code_gets_every_measurable_gate_measured_now_and_the_digest_does_not_move(self):
        packet = packet_of()
        stored, saved = self.prepared(packet, stage="complete", publication=dict(pr=31, head=HEAD),
                                      completionCheck=dict(next="complete", pr=31, head=HEAD),
                                      securityReview=dict(head=HEAD, verdict="pass", review="r1"))
        rows = rows_of(stored[SECTION])
        self.assertEqual(stored[SECTION]["head"], HEAD)
        for name in ("hosted-checks", "mergeable", "review-threads", "delivery-check", "security-review", "metadata-validation"):
            self.assertEqual(rows[name]["result"], "passed", name)
        self.assertEqual(saved["inputs"], review_inputs(dict(packet, reviewHistory=stored["reviewHistory"])))
        self.assertEqual(saved["inputs"], review_inputs(stored))

    def test_an_adopted_pull_request_gets_the_same_section_and_a_new_unresolved_thread_is_shown_failed_beside_the_pull(self):
        packet = packet_of(unresolved=[dict(thread="t9", path="x.py", line=2)], threadCount=3)
        stored, _ = self.prepared(packet, registered=False, pr=31, head=HEAD, securityReview=dict(head=HEAD, verdict="pass"))
        rows = rows_of(stored[SECTION])
        self.assertEqual(rows["review-threads"]["result"], "failed")
        self.assertEqual(len(stored["pull"]["unresolved"]), 1)
        self.assertIn("1 unresolved", rows["review-threads"]["evidence"])
        self.assertEqual(rows["security-review"]["result"], "passed")

    def test_no_recorded_security_verdict_and_a_refused_delivery_check_are_not_measured_never_passed(self):
        db = self.base.db
        db.state["tasks"] = {"19": dict(stage="complete", publication=dict(pr=31, head=HEAD))}
        with patch("kit.runtime.pull_review.review_delivery_check", return_value=dict(result="not measured", evidence="could not run")):
            self.base.job.advance(Mock(return_value=packet_of()))
        saved = db.state["jobs"][self.base.slot]["preparations"]["19"]
        rows = rows_of(json.loads(read_plan(self.base.archive, saved["evidence"]))[SECTION])
        self.assertEqual((rows["security-review"]["result"], rows["delivery-check"]["result"]), ("not measured", "not measured"))
