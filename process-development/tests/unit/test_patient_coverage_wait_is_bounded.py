"""A selection pass never waits without end for one candidate's Requirement review, not even for a Task a held Task waits on.

A review that does not end must not hold every free seat: the wait that a blocker candidate's review is given (wait=None, the
"patient" pass) has no bound, so one review that never ends holds the whole pass of new-work selection."""
import threading
import unittest

from kit.runtime import coverage_wait


class PatientWaitIsBoundedTests(unittest.TestCase):
    def test_a_patient_wait_for_a_review_that_does_not_end_gives_up_within_a_bound(self):
        release = threading.Event()
        self.addCleanup(release.set)
        self.addCleanup(coverage_wait.close)
        answers = []

        def ask():
            answers.append(coverage_wait.bounded("o/r", 1, lambda issue: release.wait(60) or dict(issue=issue, ready=True),
                                                 None, group=7))
        thread = threading.Thread(target=ask, daemon=True)
        thread.start()
        thread.join(5)
        self.assertFalse(thread.is_alive(), "the pass is still waiting for the review after 5 s: the wait has no bound")
        self.assertEqual(answers[0]["next"], "await-requirement-review")


if __name__ == "__main__":
    unittest.main()
