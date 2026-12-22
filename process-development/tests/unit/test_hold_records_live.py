"""Nothing recorded from inside the journal's writer hold goes through the change queue: against the real signed journal, through
the real advance(), an admission refused before its head is measured does not stall every writer of the host."""
import runtime_loaded  # noqa: F401
import io
import threading
import time
import unittest
from contextlib import redirect_stderr
from unittest.mock import patch

from kit.runtime import change_queue, journal, task_publication as tp
from kit.runtime.dispatch import Refused

from test_change_queue_live import Fixture


class HoldRecordsLive(unittest.TestCase):
    def setUp(self):
        self.fixture = Fixture()
        self.addCleanup(self.fixture.cleanup)
        self.serving, self.rival = self.fixture.serving, self.fixture.rival
        _, state = self.rival.read_fresh()
        state.update(owner=dict(machine="m"), tasks={
            "0": dict(stage="development", recheckClaims=True, approvedPlan="p", launchAdmission=dict(requiresStart=True)),
            "1": dict(stage="verify-task-completion", n=0)})
        self.rival.append(self.rival.read_fresh()[0], state)
        d = self.fixture.root
        self.cfg = dict(machine="m", witness=str(d/"witness"), worktree=str(d), targets={})
        for p in (patch.object(tp, "project_binding", return_value=dict(slug="fixture")),):
            p.start()
            self.addCleanup(p.stop)

    def refused_start(self):
        def gate(issue):
            raise Refused("Task #%s is not in the current iteration" % issue)
        job = tp.TaskPublication(self.cfg, self.serving, lambda: True, admission=lambda s, i: dict(claims=[]),
                                 check_start=gate, lane="starts")
        self.addCleanup(job.close)
        return job

    def test_a_start_refused_before_its_head_is_measured_neither_stalls_itself_nor_another_tasks_change(self):
        job, other = self.refused_start(), {}

        def bystander():
            time.sleep(1.0)
            begun = time.monotonic()
            future = change_queue.queue_for(self.serving).submit(
                "1", lambda live, k: None, lambda live, k: live["tasks"][k].update(n=1))
            future.result(120)
            other["took"] = time.monotonic()-begun
        with patch.object(journal, "HOLD_WAIT", 6), patch.object(tp, "RECORD_WAIT", 6), redirect_stderr(io.StringIO()):
            thread = threading.Thread(target=bystander)
            thread.start()
            begun = time.monotonic()
            job.advance()
            took = time.monotonic()-begun
            thread.join(30)
        self.assertLess(took, 3, f"the refused start held the pass {took:.1f} s on the writer lock it holds itself")
        self.assertLess(other.get("took", 99), 3, f"another Task's change waited {other.get('took')} s")
        _, final = self.rival.read_fresh()
        self.assertIn("not in the current iteration", final["tasks"]["0"]["publicationError"]["error"])
        self.assertEqual(final["tasks"]["1"]["n"], 1)

    def test_a_change_submitted_to_the_sequencer_by_a_thread_that_holds_the_writer_lock_is_refused_loudly(self):
        with self.serving.hold():
            with self.assertRaises(change_queue.QueueClosed) as caught:
                change_queue.queue_for(self.serving).submit("1", lambda live, k: None, lambda live, k: None)
        self.assertIn("writer", str(caught.exception))

    def test_a_record_without_a_measured_head_made_inside_the_hold_is_written_directly(self):
        job = self.refused_start()
        _, state = self.serving.read()
        task = state["tasks"]["0"]
        done = []

        def inside():
            with self.serving.hold():
                begun = time.monotonic()
                try:
                    job._record(tp._Turn(key="0", task=task, fence=job._fence(state, "0", task), measured_tip=None),
                                dict(publicationError=dict(stage="development", error="x")))
                except Exception as error:   # noqa: BLE001
                    done.append(repr(error))
                    return
                done.append(time.monotonic()-begun)
        with patch.object(journal, "HOLD_WAIT", 6), patch.object(tp, "RECORD_WAIT", 6):
            thread = threading.Thread(target=inside, daemon=True)
            thread.start()
            thread.join(30)
        self.assertTrue(done and not isinstance(done[0], str) and done[0] < 3,
                        f"the record waited or failed ({done}) on a lock its own submitter holds")
        self.assertEqual(self.rival.read_fresh()[1]["tasks"]["0"]["publicationError"]["error"], "x")


if __name__ == "__main__":
    unittest.main()
