"""The process lane's bounds: threads capped with every Task still served in the pass, hosted re-triggers paced by time and not by
pass, one bound for a hung Task, a busy pull request ending the step for the pass, and a spent security stage parked in the step."""
import runtime_loaded  # noqa: F401
import contextlib
import io
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from kit.runtime import task_publication as tp
from kit.runtime.dispatch import BudgetExhausted, Refused
from kit.runtime.pr_locks import PullBusy

from test_steps_lane_concurrent import HEAD, OLD, store_with

WINDOW = getattr(tp, "RETRIGGER_WINDOW", 15)
OWED = dict(next="review-task-security", head=HEAD, pr=801)
WAITING = lambda issue: dict(next="await-task-checks", head=HEAD, pr=800 + issue, checks=["pr-metadata"])   # noqa: E731


class LaneBounds(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.cfg = dict(machine="m", witness=self.dir.name + "/head", worktree=self.dir.name, targets={})
        for p in (patch.object(tp, "project_binding", return_value=dict(slug="o/r")), patch.object(tp, "advance_migrations"),
                  patch.object(tp.gate_findings, "resolve_threads", return_value=None)):
            p.start()
            self.addCleanup(p.stop)

    def job(self, store, security=None):
        job = tp.TaskPublication(self.cfg, store, lambda: True, security=security, lane="steps")
        self.addCleanup(job.close)
        return job

    def advance(self, job, complete):
        with contextlib.redirect_stderr(io.StringIO()) as heard:
            job.advance(complete=complete)
        return heard.getvalue()

    def test_no_more_workers_than_the_cap_run_at_once_and_every_task_is_served_in_the_pass_nearest_first(self):
        keys = [str(n) for n in range(1, 11)]
        store, inside, peak, order = store_with(*keys), [], [], []

        def complete(binding, state, issue, storage, qa_storage, fence):
            order.append(issue)
            inside.append(1)
            peak.append(len(inside))
            time.sleep(0.15)
            inside.pop()
            return WAITING(issue)
        with patch.object(tp, "STEP_THREADS", 3, create=True):
            self.advance(self.job(store), complete)
        self.assertLessEqual(max(peak), 3)
        self.assertEqual(sorted(order), list(range(1, 11)), "every Task was served in the one pass")
        self.assertEqual(order[:3], [1, 2, 3], "the nearest to the merge first")
        self.assertEqual([store.state["tasks"][k]["completionCheck"]["head"] for k in keys], [HEAD] * 10)

    def test_hosted_re_triggers_are_paced_by_a_window_of_time_not_by_the_pass(self):
        store = store_with("1")
        job, clock, made = self.job(store), [100.0], []

        def route(binding, state, issue, storage, result, *, rerun, reran, ready, reopen, member):
            try:
                rerun("o/r", 1)
                made.append(clock[0])
            except Refused:
                made.append(None)
        task = store.state["tasks"]["1"]
        turn = tp._Turn(binding=dict(), state=store.state, key="1", task=task, issue=1, witness=tp.Path(self.dir.name)/"w",
                        fence=Mock(), measured_tip=None)
        with patch.object(tp.gate_findings, "route", route), patch.object(tp.gate_findings, "rerun_failed"), \
                patch.object(tp.time, "monotonic", lambda: clock[0]), patch.object(tp.gate_findings, "announce"):
            for at in (100.0, 100.1, 100.2, 100.3, 100.4+WINDOW, 100.5+WINDOW):
                clock[0] = at
                job._gate_findings(turn, dict(next="resolve-task-gates", failed=["x"]), stall=False)
        self.assertEqual([m is not None for m in made], [True, True, False, False, True, True])

    def test_a_hung_task_costs_one_bound_in_its_pass_and_gets_its_new_worker_in_the_next(self):
        store, calls = store_with("1", "2"), []
        release = threading.Event()
        self.addCleanup(release.set)

        def complete(binding, state, issue, storage, qa_storage, fence):
            calls.append(issue)
            if issue == 1:
                release.wait(4)   # a worker of Task 1 that never returns
            return WAITING(issue)
        job = self.job(store)
        with patch.object(tp, "STEP_HANG", 0.6), patch.object(tp, "STEP_GAP", 30):
            begun = time.monotonic()
            self.advance(job, complete)
            took = time.monotonic()-begun
            self.assertLess(took, 1.5, f"the pass waited {took:.1f} s: more than one bound for the hung Task")
            self.assertEqual(calls.count(1), 1, "its new worker is the next pass's")
            self.advance(job, complete)
        self.assertEqual(calls.count(1), 2)

    def test_a_busy_pull_request_ends_the_step_for_the_pass_without_an_immediate_second_run(self):
        store, calls = store_with("1"), []

        def complete(binding, state, issue, storage, qa_storage, fence):
            calls.append(issue)
            raise PullBusy("pull request #801 is being written by another worker")
        self.advance(self.job(store), complete)
        self.assertEqual(calls, [1])

    def test_a_security_stage_with_no_turn_left_is_parked_in_the_step_that_found_the_answer(self):
        store = store_with("1")
        store.state.update(epoch=1, actions=dict(lead=dict(id="lead", issue=1, stage="issue-team", status="acknowledged", epoch=1)),
                           issueTeams={"1": "lead"}, stages={}, landedTasks={})
        job = self.job(store, security=Mock(side_effect=BudgetExhausted("stage limit reached")))
        heard = self.advance(job, lambda *a: dict(OWED))
        self.assertEqual(store.state["tasks"]["1"]["stage"], "owner-decision", heard)


if __name__ == "__main__":
    unittest.main()
