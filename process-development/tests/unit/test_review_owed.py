"""A finished Task re-measured for a Not Ready verdict or a sweep flag, whose answer owes the security review, has the review
reserved in that step; one whose record owes it with none reserved is re-driven by the lane and said by the wait-fault monitor."""
import runtime_loaded  # noqa: F401
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from kit.runtime import task_publication as tp, wait_faults
from test_steps_lane_concurrent import store_with, HEAD

OWED = dict(next="review-task-security", head=HEAD, pr=801)


class ReviewOwedTests(unittest.TestCase):
    def setUp(self):
        for p in (patch.object(tp, "project_binding", return_value=dict(slug="o/r")), patch.object(tp, "advance_migrations"),
                  patch.object(tp.gate_findings, "resolve_threads", return_value=None)):
            p.start()
            self.addCleanup(p.stop)

    def finished(self, **extra):
        store = store_with("1")
        store.state["tasks"]["1"].update(stage="complete", completionCheck=dict(OWED), **extra)
        store.state.update(actions={}, issueTeams={}, stages={}, landedTasks={})
        return store

    def lane(self, store, flagged=()):
        d = tempfile.mkdtemp()
        calls, measured = [], []
        meta = SimpleNamespace(flagged=set(flagged), run=lambda *a, **k: [])
        job = tp.TaskPublication(dict(machine="m", witness=d+"/head", worktree=d, targets={}), store, lambda: True,
                                 security=lambda *a: calls.append(1) or dict(reserved=True), metadata=meta, lane="main")
        job._host_refusal = lambda *a: None
        job._follow_up = lambda *a: None
        self.addCleanup(job.close)
        job.advance(complete=lambda *a: measured.append(1) or dict(OWED))
        return calls, measured

    def test_a_finished_task_flagged_by_the_sweep_whose_measurement_owes_the_review_has_it_reserved_in_that_step(self):
        store = self.finished()
        calls, measured = self.lane(store, flagged={"1"})
        self.assertEqual((len(measured), len(calls)), (1, 1), "measured once, and the review it owes reserved in the step")
        self.assertEqual(store.state["tasks"]["1"]["stage"], "verify-task-completion")

    def test_a_finished_task_whose_record_owes_a_review_with_none_reserved_is_measured_and_reserved_by_the_lane(self):
        store = self.finished()
        calls, measured = self.lane(store)
        self.assertEqual((len(measured), len(calls)), (1, 1))

    def test_a_finished_task_whose_review_is_reserved_is_left_alone(self):
        store = self.finished()
        store.state["stages"]["1/security"] = ["a1"]
        store.state["actions"]["a1"] = dict(head=HEAD, issue=1, stage="security", status="reserved")
        calls, measured = self.lane(store)
        self.assertEqual((len(measured), len(calls)), (0, 0))

    def test_a_review_owed_and_not_reserved_for_a_minute_is_a_wait_fault_and_clears_when_reserved(self):
        store = self.finished()
        state = store.state
        found = wait_faults.faults(state, [], 1000, None, {"reserve|1": 900})
        self.assertEqual([(f["issue"], f["kind"]) for f in found], [(1, "review-unreserved")])
        self.assertEqual(wait_faults.faults(state, [], 1000, None, {"reserve|1": 960}), [], "not yet a minute")
        state["stages"]["1/security"] = ["a1"]
        state["actions"]["a1"] = dict(head=HEAD, issue=1, stage="security", status="reserved")
        self.assertEqual(wait_faults.faults(state, [], 1000, None, {"reserve|1": 900}), [])


if __name__ == "__main__":
    unittest.main()
