"""A delivery-review loop the process corrected without changing the head (a risk recheck, a security or QA turn that settled
approved after the last review) is owed a new review, once per correction, by the one decision the scheduled job and the
request on demand share; and the review limit is a stop the Director reads, lifted when the process corrected after it."""
import unittest
from unittest.mock import Mock, patch

from kit.runtime.delivery_review import review_step
from kit.runtime.dispatch import BudgetExhausted
from kit.runtime.review_on_demand import owed_reviews
from kit.runtime.scheduled_review import ScheduledReview
from test_effects import MemoryStore
from test_review_on_demand import HEAD, complete
from test_review_on_demand_owed import run

RERUNS = 2


def judged(state, issue, number, *, disposition="exhausted", at=100):
    """A delivery review that ended WITH a verdict (an assessment), the shape of the live loop: Not Ready, then exhausted."""
    run(state, issue, number, disposition=disposition, at=at)
    state["actions"][f"r{issue}-{number}"]["assessment"] = "digest"


def corrected(state, issue, stage="conformance", at=500, disposition="approved"):
    """A turn of this Task that settled approved after the reviews: the correction of what they judged."""
    name = f"{stage}-{issue}-{at}"
    state["actions"][name] = dict(id=name, issue=issue, stage=stage, status="settled", disposition=disposition,
                                  reservedAt=at, settledAt=at + 50)
    state.setdefault("stages", {}).setdefault(f"{issue}/{stage}", []).append(name)


class CorrectedTests(unittest.TestCase):
    """A review loop the process corrected without changing the head is owed a new review, once per correction."""
    def setUp(self):
        self.db = MemoryStore()
        self.db.state.update(project="o/r", owner=dict(machine="host", terminal="t1"), actions={})
        self.db.state.setdefault("tasks", {})
        self.state = self.db.state
        complete(self.state, 19)
        for number in range(RERUNS + 3):
            judged(self.state, 19, number)

    def runs(self):
        return [self.state["actions"][name] for name in self.state["stages"]["19/delivery-review"]]

    def test_a_loop_whose_risk_recheck_and_security_review_settled_approved_after_it_is_owed_a_review_on_demand(self):
        self.assertEqual(owed_reviews(self.state), {})
        corrected(self.state, 19, "conformance", at=500)
        corrected(self.state, 19, "security", at=600)
        self.assertEqual(list(owed_reviews(self.state)), ["19"])

    def test_the_scheduled_job_takes_the_same_loop_through_the_same_decision(self):
        corrected(self.state, 19, "conformance", at=500)
        self.assertEqual(review_step(self.state, 19, self.runs(), "")[0], "again")

    def test_a_loop_nothing_corrected_stays_at_its_limit(self):
        self.assertEqual(review_step(self.state, 19, self.runs(), "")[0], None)

    def test_the_reviews_after_the_correction_count_toward_a_fresh_limit(self):
        corrected(self.state, 19, "conformance", at=500)
        for number in range(10, 10 + RERUNS):
            run(self.state, 19, number, at=900)
        self.assertEqual(review_step(self.state, 19, self.runs(), "")[0], "again")
        run(self.state, 19, 20, at=900)
        self.assertEqual(review_step(self.state, 19, self.runs(), "")[0], "stop")


class StopTests(unittest.TestCase):
    """The review limit is a stop the Director reads, and a stop the process corrected is lifted: never a rest for ever."""
    def setUp(self):
        self.db = MemoryStore()
        self.db.state.update(project="o/r", owner=dict(machine="host", terminal="t1"), actions={})
        self.db.state.setdefault("tasks", {})
        self.state = self.db.state
        complete(self.state, 19)
        for number in range(RERUNS + 3):
            judged(self.state, 19, number)
        self.state["deliveryReviewStops"] = {"19": dict(issue=19, stage="delivery-review", next="reconcile-final-review",
                                                        last="r19-4", evidence="e", pr=119, head=HEAD)}
        self.launched = []
        with patch("kit.runtime.scheduled_review.ThreadPoolExecutor"):
            self.job = ScheduledReview(dict(machine="host", worktree="/nowhere", witness="/nowhere/w"), self.db, lambda: True,
                                       launch=lambda *args: self.launched.append(args) or True, publish=Mock())
        self.job.record = Mock()
        self.row = dict(issue=19, pr=119, head=HEAD)
        self.prepared = dict(next="review-evidence", pr=119, head=HEAD, evidence="e")

    def launch(self):
        return self.job.launch_review(self.state, "slot", dict(), self.row, self.prepared, (None, "19"), "cause", [])

    def test_a_stop_recorded_before_a_correction_is_lifted_and_the_review_is_launched(self):
        corrected(self.state, 19, "conformance", at=500)
        self.assertTrue(self.launch())
        self.assertEqual((len(self.launched), self.job.record.call_count), (1, 0))

    def test_a_stop_nothing_corrected_stays_and_is_recorded_for_the_director(self):
        self.assertTrue(self.launch())
        self.assertEqual((self.launched, self.job.record.call_args.args[4]["next"]), ([], "review-limit"))

    def test_a_budget_spent_with_nothing_corrected_records_the_stop_for_the_director(self):
        del self.state["deliveryReviewStops"]
        self.job.launch = Mock(side_effect=BudgetExhausted("stage limit reached"))
        self.assertTrue(self.launch())
        self.assertEqual(self.job.record.call_args.args[4]["next"], "review-limit")


if __name__ == "__main__":
    unittest.main()
