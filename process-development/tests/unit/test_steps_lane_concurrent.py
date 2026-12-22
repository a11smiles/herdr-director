"""The process lane serves different Tasks at the same time: one Task's slow measurement never holds another Task's step.

#345's measurement waited 24 minutes behind the other Tasks' measurements because one worker served the lane. A Task's own
steps stay one at a time; the journal's fence and conflict retry keep concurrent records correct."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import tempfile
import threading
import unittest
from unittest.mock import patch

from kit.runtime import task_publication as tp

HEAD, OLD = "2" * 40, "e" * 40


def store_with(*keys):
    from test_effects import MemoryStore

    class Locked(MemoryStore):
        guard = threading.Lock()

        def read(self):
            with self.guard:
                return super().read()

        def append(self, base, state):
            with self.guard:
                return super().append(base, state)
    store = Locked()
    store.state.update(owner=dict(machine="m"), project="o/r", tasks={
        key: dict(stage="verify-task-completion", active=None, publication=dict(pr=800 + int(key), head=HEAD),
                  completionCheck=dict(head=OLD, next="complete", pr=800 + int(key))) for key in keys})
    return store


class ConcurrentLaneTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.cfg = dict(machine="m", witness=self.dir.name + "/head", worktree=self.dir.name, targets={})
        for p in (patch.object(tp, "project_binding", return_value=dict(slug="o/r")), patch.object(tp, "advance_migrations"),
                  patch.object(tp.gate_findings, "resolve_threads", return_value=None)):
            p.start()
            self.addCleanup(p.stop)

    def run_lane(self, store, complete, security=None, timeout=10):
        job = tp.TaskPublication(self.cfg, store, lambda: True, security=security, lane="steps")
        self.addCleanup(job.close)
        thread = threading.Thread(target=lambda: job.advance(complete=complete), daemon=True)
        thread.start()
        return thread

    def test_a_second_tasks_step_and_review_complete_while_the_first_tasks_measurement_is_blocked(self):
        store = store_with("1", "2")
        release, second_reviewed = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def complete(binding, state, issue, storage, qa_storage, fence):
            if issue == 1:
                release.wait(20)
            return dict(next="review-task-security", head=HEAD, pr=800 + issue)

        def security(binding, state, issue, storage, fence):
            fence()
            if issue == 2:
                second_reviewed.set()
            return {}
        thread = self.run_lane(store, complete, security)
        self.assertTrue(second_reviewed.wait(8), "the second Task waits behind the first Task's blocked measurement")
        self.assertEqual(store.state["tasks"]["2"]["completionCheck"]["next"], "review-task-security")
        self.assertEqual(store.state["tasks"]["1"]["completionCheck"]["head"], OLD, "the first is still being measured")
        release.set()
        thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertEqual(store.state["tasks"]["1"]["completionCheck"]["head"], HEAD)

    def test_two_tasks_recording_in_the_same_instant_both_land(self):
        store = store_with("1", "2", "3")
        gate = threading.Barrier(3, timeout=8)

        def complete(binding, state, issue, storage, qa_storage, fence):
            gate.wait()   # every measurement ends, and writes, at once
            return dict(next="await-task-checks", head=HEAD, pr=800 + issue, checks=["pr-metadata"])
        self.run_lane(store, complete).join(15)
        self.assertEqual([store.state["tasks"][k]["completionCheck"]["head"] for k in "123"], [HEAD] * 3)

    def test_one_task_is_never_served_twice_at_once(self):
        store = store_with("1")
        inside, seen = [], []

        def complete(binding, state, issue, storage, qa_storage, fence):
            inside.append(1)
            seen.append(len(inside))
            threading.Event().wait(0.3)
            inside.pop()
            return dict(next="await-task-checks", head=HEAD, pr=801, checks=["pr-metadata"])
        self.run_lane(store, complete).join(15)
        self.assertEqual(max(seen), 1)

    def test_with_one_task_blocked_every_other_task_finishes_its_step_in_the_one_pass(self):
        keys = [str(n) for n in range(1, 9)]
        store = store_with(*keys)
        release = threading.Event()
        self.addCleanup(release.set)

        def complete(binding, state, issue, storage, qa_storage, fence):
            if issue == 1:
                release.wait(20)
            return dict(next="await-task-checks", head=HEAD, pr=800 + issue, checks=["pr-metadata"])
        thread = self.run_lane(store, complete)
        deadline = __import__("time").monotonic() + 8
        while __import__("time").monotonic() < deadline and any(store.state["tasks"][k]["completionCheck"]["head"] != HEAD for k in keys[1:]):
            threading.Event().wait(0.05)
        self.assertEqual([store.state["tasks"][k]["completionCheck"]["head"] for k in keys[1:]], [HEAD] * 7)
        self.assertTrue(thread.is_alive(), "the pass is still in hand of the blocked Task")
        release.set()
        thread.join(10)

    def test_a_hung_worker_is_replaced_for_its_task_alone_and_leaves_no_thread_behind(self):
        store = store_with("1", "2")
        release, calls = threading.Event(), []
        self.addCleanup(release.set)

        def complete(binding, state, issue, storage, qa_storage, fence):
            calls.append(issue)
            if issue == 1 and calls.count(1) == 1:
                release.wait(20)   # the first worker of Task 1 never returns
            return dict(next="await-task-checks", head=HEAD, pr=800 + issue, checks=["pr-metadata"])
        with patch.object(tp, "STEP_HANG", 0.5), patch.object(tp, "STEP_GAP", 30):
            thread = self.run_lane(store, complete)
            thread.join(10)
            self.assertFalse(thread.is_alive())
            self.assertEqual(calls.count(1), 1, "its new worker is the next pass's")
            self.assertEqual(calls.count(2), 1, "Task 2 was not touched")
            self.run_lane(store, complete).join(10)
        self.assertEqual(calls.count(1), 2, "Task 1 got a new worker")
        self.assertEqual(store.state["tasks"]["1"]["completionCheck"]["head"], HEAD)
        release.set()
        threading.Event().wait(0.5)
        self.assertEqual([t.name for t in threading.enumerate() if t.name.startswith("step-")], [])

    def test_eight_measurements_ending_together_are_recorded_by_one_append_in_order(self):
        keys = [str(n) for n in range(1, 9)]
        store = store_with(*keys)
        appends, real = [], store.append
        store.append = lambda base, state: appends.append(1) or real(base, state)
        gate = threading.Barrier(8, timeout=8)

        def complete(binding, state, issue, storage, qa_storage, fence):
            gate.wait()
            return dict(next="await-task-checks", head=HEAD, pr=800 + issue, checks=["pr-metadata"])
        self.run_lane(store, complete).join(15)
        self.assertEqual([store.state["tasks"][k]["completionCheck"]["head"] for k in keys], [HEAD] * 8)
        self.assertLessEqual(len(appends), 2, "each worker wrote the journal itself")

    def test_a_step_that_took_time_is_logged_and_recorded_on_the_tasks_row_with_what_it_waited_for(self):
        import io
        from contextlib import redirect_stderr
        store = store_with("1")

        def complete(binding, state, issue, storage, qa_storage, fence):
            threading.Event().wait(0.3)
            return dict(next="await-task-checks", head=HEAD, pr=801, checks=["pr-metadata"])
        with patch.object(tp, "STEP_NOTE", 0.1), redirect_stderr(io.StringIO()) as said:
            self.run_lane(store, complete).join(15)
        row = store.state["tasks"]["1"]["processLog"]
        self.assertEqual([entry["stage"] for entry in row], ["verify-task-completion"])
        self.assertGreaterEqual(row[0]["ended"] - row[0]["begun"], 0)
        self.assertIn("waited", row[0])
        self.assertRegex(said.getvalue(), r"Process step of Task #1 at verify-task-completion took 0\.\d s")

    def test_a_wait_fault_of_a_step_is_cleared_by_the_one_pass_that_runs_the_step(self):
        # The re-drive of the monitor is the lane itself: a step past its one-minute bound is served in the next pass, and the
        # fault (broker log and the panel's waitFaults only, never an Alert) is gone once the measurement is recorded.
        from kit.runtime import foresee, wait_faults
        store = store_with("601")
        task = store.state["tasks"]["601"]
        task.update(slotEpoch=3, slotWait=100, slotYielded=100, completionCheck=None,
                    seatYields=[dict(kind="process", mark="old", at=100, reason="r")])
        store.state.update(epoch=3, landedTasks={}, stages={}, slotLent={}, issueTeams={}, actions={})

        def faults(now):
            state = store.read()[1]
            return wait_faults.faults(state, foresee.waiting(state, now, 3), now, 3, {})
        self.assertEqual([f["kind"] for f in faults(300)], ["process-step"])
        self.run_lane(store, lambda *args: dict(next="await-task-checks", head=HEAD, pr=801, checks=["pr-metadata"])).join(15)
        self.assertEqual(faults(300), [])


if __name__ == "__main__":
    unittest.main()
