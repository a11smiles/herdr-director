"""A completion measurement that says a review is owed reserves that review in the same step, not one whole pass later.

Task #345's shape: its published head is measured at verify-task-completion and the answer is review-task-security. The
step used to record the answer and dispatch the review only when a later pass measured the same answer again, so every
Task paid a whole pass of the process lane (every other Task's measurement, minutes each) between the answer and the turn."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import task_publication as tp

HEAD, OLD = "2" * 40, "e" * 40


class SamePassTests(unittest.TestCase):
    def setUp(self):
        from test_effects import MemoryStore
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.dir = scratch.name
        self.store = MemoryStore()
        self.store.state.update(owner=dict(machine="m"), project="o/r",
                                tasks={"345": dict(stage="verify-task-completion", active=None, publication=dict(pr=836, head=HEAD),
                                                   completionCheck=dict(head=OLD, next="complete", pr=836))})
        self.cfg = dict(machine="m", witness=self.dir + "/head", worktree=self.dir, targets={})
        for p in (patch.object(tp, "project_binding", return_value=dict(slug="o/r")), patch.object(tp, "advance_migrations"),
                  patch.object(tp, "link_task"), patch.object(tp.gate_findings, "resolve_threads", return_value=None)):
            p.start()
            self.addCleanup(p.stop)
        self.measured, self.reviewed = [], []

    def run_pass(self, answer, *, security_changes=None):
        def complete(binding, state, issue, storage, qa_storage, fence):
            self.measured.append(issue)
            return dict(answer)

        def security(binding, state, issue, storage, fence):
            fence()   # the real dispatch fences against the record it was handed
            self.reviewed.append((issue, state["tasks"][str(issue)]["completionCheck"]))
            return security_changes or {}
        job = tp.TaskPublication(self.cfg, self.store, lambda: True, security=security, lane="steps")
        self.addCleanup(job.close)
        job.advance(complete=complete)

    def test_the_review_a_measurement_owes_is_reserved_in_the_step_that_recorded_it(self):
        answer = dict(next="review-task-security", head=HEAD, pr=836)
        self.run_pass(answer)
        self.assertEqual(self.store.state["tasks"]["345"]["completionCheck"], answer)
        self.assertEqual(self.reviewed, [(345, answer)], "one pass reserved no review: it waits for another measurement")
        self.assertEqual(self.measured, [345])

    def test_the_review_is_not_reserved_for_an_answer_that_owes_none(self):
        self.run_pass(dict(next="await-task-checks", head=HEAD, pr=836, checks=["pr-metadata"]))
        self.assertEqual(self.reviewed, [])

    def test_what_the_review_returns_is_recorded_on_the_task(self):
        self.run_pass(dict(next="review-task-security", head=HEAD, pr=836), security_changes=dict(securityReview=dict(head=HEAD)))
        self.assertEqual(self.store.state["tasks"]["345"]["securityReview"], dict(head=HEAD))


if __name__ == "__main__":
    unittest.main()
