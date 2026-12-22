"""What the independent review of the steps lane found: a busy pull request starves the sweep, an unchanged step writes the
journal, a hung worker costs its Task every pass, a failed read kills the sequencer, a late change is never answered, and routine
waits are not faults of the one-minute bound."""
import runtime_loaded  # noqa: F401
import io
import json
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr
from unittest.mock import Mock, patch

from kit.runtime import change_queue, metadata_assessment as assessment, pr_locks, task_publication as tp, task_security, wait_faults
from kit.runtime.journal import Conflict
from test_steps_lane_concurrent import HEAD, store_with
from test_wait_faults import row


class _Checkout:
    def __init__(self, binding):
        pass

    def __enter__(self):
        return dict(root="/r")

    def __exit__(self, *args):
        return False


class SweepTests(unittest.TestCase):
    def test_pull_requests_a_step_is_writing_do_not_use_up_the_cycles_slots(self):
        now, repaired = [0], []
        sweep = assessment.MetadataSweep(dict(), None, lambda: True, clock=lambda: now[0], every=1800, batch=2)
        pulls = lambda binding, state: [(n, "h%d" % n, n, False) for n in (901, 902, 903, 904, 905)]

        def task(cfg, state, source, pr, head, issue, **kw):
            repaired.append(pr)
            return "valid"
        held, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def holder():
            with pr_locks.pr_lock(901), pr_locks.pr_lock(902):
                held.set()
                release.wait(30)
        threading.Thread(target=holder, daemon=True).start()
        held.wait()
        sweep.run(dict(root="/r"), dict(actions={}, migrationInventory={}), pulls=pulls, checkout=lambda b: _Checkout(b),
                  measure=Mock(), task=task, train=Mock())
        self.assertEqual(repaired, [903, 904], "two busy pull requests used both slots of the cycle")


class UnchangedStepTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.cfg = dict(machine="m", witness=self.dir.name + "/head", worktree=self.dir.name, targets={})
        for p in (patch.object(tp, "project_binding", return_value=dict(slug="o/r")), patch.object(tp, "advance_migrations"),
                  patch.object(tp.gate_findings, "resolve_threads", return_value=None)):
            p.start()
            self.addCleanup(p.stop)

    def lane(self, store, complete):
        job = tp.TaskPublication(self.cfg, store, lambda: True, lane="steps")
        self.addCleanup(job.close)
        with patch.object(tp, "STEP_NOTE", 0.1), redirect_stderr(io.StringIO()):
            job.advance(complete=complete)

    def test_a_step_that_measured_the_same_answer_writes_nothing_to_the_journal(self):
        store = store_with("1")
        same = dict(next="await-task-checks", head=HEAD, pr=801, checks=["pr-metadata"])
        store.state["tasks"]["1"]["completionCheck"] = dict(same)

        def complete(*args):
            time.sleep(0.3)
            return dict(same)
        self.lane(store, complete)   # the first pass notes when the wait began, once
        settled = store.tip
        rows = len(store.state["tasks"]["1"].get("processLog", []))
        for _ in range(3):
            self.lane(store, complete)
        self.assertEqual((store.tip, len(store.state["tasks"]["1"].get("processLog", []))), (settled, rows))

    def test_a_step_that_changed_something_logs_its_time_in_the_same_append_as_its_result(self):
        store = store_with("1")

        def complete(*args):
            time.sleep(0.3)
            return dict(next="await-task-checks", head=HEAD, pr=801, checks=["pr-metadata"])
        self.lane(store, complete)
        threading.Event().wait(0.5)
        self.assertEqual(store.tip, 1, "the result and its timing are two appends")
        self.assertEqual([r["stage"] for r in store.state["tasks"]["1"]["processLog"]], ["verify-task-completion"])


class HungWorkerTests(unittest.TestCase):
    def test_a_task_whose_worker_hangs_costs_the_pass_one_bound_once_and_the_other_tasks_are_served_every_pass(self):
        store = store_with("1", "2")
        release, served = threading.Event(), []
        self.addCleanup(release.set)
        d = tempfile.mkdtemp()
        cfg = dict(machine="m", witness=d + "/head", worktree=d, targets={})

        def complete(binding, state, issue, *args):
            served.append(issue)
            if issue == 1:
                release.wait(60)   # every worker of Task 1 hangs
            return dict(next="await-task-checks", head=HEAD, pr=800 + issue, checks=["c%d" % len(served)])
        with patch.object(tp, "project_binding", return_value=dict(slug="o/r")), patch.object(tp, "advance_migrations"), \
                patch.object(tp.gate_findings, "resolve_threads", return_value=None), patch.object(tp, "STEP_HANG", 1.0), \
                redirect_stderr(io.StringIO()):
            job = tp.TaskPublication(cfg, store, lambda: True, lane="steps")
            self.addCleanup(job.close)
            took = []
            for _ in range(3):
                begun = time.monotonic()
                pass_ = threading.Thread(target=lambda: job.advance(complete=complete), daemon=True)
                pass_.start()
                pass_.join(8)
                took.append(time.monotonic()-begun)
                self.assertFalse(pass_.is_alive(), f"the pass never ends while a Task's workers hang: {took}")
        self.assertLess(took[1], 0.8, f"pass 2 waited for the hung Task again: {took}")
        self.assertLess(took[2], 0.8, f"pass 3 waited for the hung Task again: {took}")
        self.assertEqual(served.count(2), 3, "the other Task was served in every pass")
        stuck = [t for t in threading.enumerate() if t.name == "step-1"]
        self.assertLessEqual(len(stuck), 2, "a blocked thread was left behind in every pass")


class SecurityPostTests(unittest.TestCase):
    ACTION = dict(pr=7, head="a" * 40, assessment="x" * 8)
    REPORT = dict(verdict="pass", findings=[])

    def publish(self, reads, run):
        return task_security.publish_security(dict(slug="o/r"), self.ACTION, self.REPORT, "m", lambda: None, harness="codex",
                                              read=reads, run=run)

    def holder(self, seconds):
        held = threading.Event()

        def hold():
            with pr_locks.pr_lock(7):
                held.set()
                threading.Event().wait(seconds)
        threading.Thread(target=hold, daemon=True).start()
        held.wait(2)

    def test_a_review_another_worker_posted_while_this_one_waited_for_the_pull_request_is_not_posted_twice(self):
        body = ('<!-- security-review: ' + json.dumps(dict(level="intermediate", assessor="codex:m", verdict="pass")) +
                ' -->\n<!-- process-assessment: ' + self.ACTION["assessment"] + ' -->')
        seen = []

        def reads(args):
            if args == ["api", "user"]:
                return dict(login="bot")
            if "/reviews" in args[-1]:
                seen.append(1)   # the first look finds none; the look under the lock finds the other worker's review
                return [[dict(id=5, body=body, user=dict(login="bot"), commit_id="a" * 40, state="COMMENTED")] if len(seen) > 1 else []]
            if "/comments" in args[-1]:
                return [[]]
            return dict(head=dict(sha="a" * 40))
        self.holder(0.3)   # the first worker is mid-POST
        run = Mock()
        self.publish(reads, run)
        self.assertEqual(run.call_count, 0, "the second worker posted after the first had")

    def test_a_worker_that_cannot_get_the_pull_request_within_its_bound_posts_nothing(self):
        self.holder(2)
        run = Mock()
        with patch.object(pr_locks, "WRITE_WAIT", 0.2), self.assertRaises(Exception):
            self.publish(lambda args: dict(login="bot") if args == ["api", "user"] else [[]], run)
        run.assert_not_called()


class QueueFailureTests(unittest.TestCase):
    def test_one_failed_read_is_asked_again_and_the_change_lands(self):
        from test_effects import MemoryStore

        class Once(MemoryStore):
            n = 0

            def read(self):
                Once.n += 1
                if Once.n == 1:
                    raise OSError("remote unreachable once")
                return super().read()
        store = Once()
        store.state["tasks"] = {"1": {}}
        queue = change_queue.ChangeQueue(store, pause=0)
        self.addCleanup(queue.close)
        future = queue.submit("1", lambda s, k: None, lambda s, k: s["tasks"][k].update(a=1))
        self.assertEqual(future.result(5), store.tip)
        self.assertEqual(store.state["tasks"]["1"], dict(a=1))

    def test_a_batch_whose_conflicts_never_clear_is_applied_one_change_at_a_time_before_any_fails(self):
        from test_effects import MemoryStore
        store = MemoryStore()
        store.state["tasks"] = {str(n): {} for n in range(3)}
        real, calls = store.append, []

        def append(base, state):
            calls.append(1)
            if len(calls) <= 3:
                raise Conflict()
            return real(base, state)
        store.append = append
        queue = change_queue.ChangeQueue(store, tries=3, pause=0, window=0.3)
        self.addCleanup(queue.close)
        futures = [queue.submit(str(n), lambda s, k: None, lambda s, k: s["tasks"][k].update(done=1)) for n in range(3)]
        for future in futures:
            future.result(5)
        self.assertEqual([store.state["tasks"][str(n)] for n in range(3)], [dict(done=1)] * 3)

    def test_a_change_submitted_while_a_dying_sequencer_drains_is_answered_not_left_waiting(self):
        from test_effects import MemoryStore

        class S(MemoryStore):
            def read(self):
                raise SystemExit("killed")
        queue = change_queue.ChangeQueue(S())
        late = []
        original = queue._drain

        def drain():
            found = original()
            if threading.current_thread().name == "journal-sequencer" and not late:
                thread = threading.Thread(target=lambda: late.append(queue.submit("1", lambda s, k: None, lambda s, k: None)))
                thread.start()
                thread.join()
            return found
        queue._drain = drain
        with redirect_stderr(io.StringIO()):
            first = queue.submit("1", lambda s, k: None, lambda s, k: None)
            time.sleep(1.5)
        self.assertTrue(first.done())
        self.assertTrue(late[0].done(), "the change submitted during the drain is never answered")


class RoutineWaitTests(unittest.TestCase):
    def test_only_the_steps_made_fast_are_faults_at_one_minute(self):
        for stage in ("adjudicate-delivery-gate", "await-admission", "criterion", "parked", "returned"):
            state = dict(tasks={"123": {}})
            found = wait_faults.faults(state, [row(stage=stage, place="process")], 5 * 60)
            self.assertEqual(found, [], stage)
        found = wait_faults.faults(dict(tasks={"123": {}}), [row(stage="verify-task-completion", place="process")], 5 * 60)
        self.assertEqual([f["kind"] for f in found], ["process-step"])


class CloseTests(unittest.TestCase):
    def test_closing_the_lane_does_not_wait_for_a_step_in_hand(self):
        store = store_with("1")
        release, began = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        d = tempfile.mkdtemp()
        cfg = dict(machine="m", witness=d + "/head", worktree=d, targets={})

        def complete(*args):
            began.set()
            release.wait(30)
            return dict(next="await-task-checks", head=HEAD, pr=801, checks=["x"])
        with patch.object(tp, "project_binding", return_value=dict(slug="o/r")), patch.object(tp, "advance_migrations"), \
                patch.object(tp.gate_findings, "resolve_threads", return_value=None):
            job = tp.TaskPublication(cfg, store, lambda: True, lane="steps")
            real = job.advance
            job.advance = lambda: real(complete=complete)
            job.poll()
            self.assertTrue(began.wait(5))
            asked = time.monotonic()
            job.close()
            self.assertLess(time.monotonic() - asked, 1.0, "close waited for the step in hand")


if __name__ == "__main__":
    unittest.main()
