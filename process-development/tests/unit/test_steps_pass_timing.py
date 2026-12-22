"""A pass of the steps lane that is slow or leaves a Task unserved says so in one line: how long it took, what each Task
took and how it ended, which Tasks it did not reach and why, how long it waited for the pull request write lock, and what
it lost. A quick pass that served everything says nothing, and the journal is the same either way."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import io
import json
import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime import task_publication as tp
from kit.runtime.journal import Conflict
from test_effects import MemoryStore


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class Held:
    """A write lock another lane holds for `wait` seconds of the fake clock."""
    def __init__(self, clock, wait):
        self.clock, self.wait = clock, wait

    def __enter__(self):
        self.clock.now += self.wait

    def __exit__(self, *exc):
        return False


class StepsPassTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.store = MemoryStore()
        self.store.state.update(owner=dict(machine="m"), project="o/r", tasks={})
        self.cfg = dict(machine="m", witness=scratch.name + "/head", worktree=scratch.name, targets={})
        self.clock = Clock()
        for p in (patch.object(tp, "project_binding", return_value=dict(slug="o/r")), patch.object(tp, "advance_migrations"),
                  patch.object(tp, "link_task"), patch.object(tp, "check_iteration")):
            p.start()
            self.addCleanup(p.stop)

    def tasks(self, **stages):
        self.store.state["tasks"] = {key: dict(stage=stage, active=None) for key, stage in stages.items()}

    def run_pass(self, step, restarting=None, lock=None):
        job = tp.TaskPublication(self.cfg, self.store, lambda: True, lane="steps")
        self.addCleanup(job.close)
        job.clock = self.clock
        if restarting:
            job.restarting = restarting
        log = io.StringIO()
        with patch.object(job, "_changes", side_effect=step), patch("sys.stderr", log), patch.object(tp.time, "sleep"), \
                patch.object(tp, "PR_WRITES", lock if lock is not None else tp.PR_WRITES):
            job.advance()
        return log.getvalue()

    def slow(self, seconds, changes=None):
        def step(turn):
            self.clock.now += seconds
            return changes
        return step

    def test_a_slow_step_is_named_with_its_seconds_and_how_it_ended(self):
        self.tasks(**{"12": "verify-task-completion"})
        said = self.run_pass(self.slow(96, dict(completionCheck=dict(next="complete"))))
        self.assertIn("Steps pass took 96 s: #12 verify-task-completion 96 s advanced", said)

    def test_a_pass_ended_by_a_restart_names_the_tasks_it_did_not_reach_and_why(self):
        self.tasks(**{"5": "verify-task-completion", "6": "publish-task-pr", "7": "publish-task-pr"})
        seen = []
        said = self.run_pass(lambda turn: seen.append(turn.key), restarting=lambda: len(seen) >= 1)
        self.assertEqual(seen, ["5"])
        self.assertIn("#6 not reached (restart pending)", said)
        self.assertIn("#7 not reached (restart pending)", said)
        self.assertNotIn("#5 not reached", said)

    def test_a_result_dropped_because_the_record_moved_is_named_in_the_line(self):
        self.tasks(**{"5": "verify-task-completion"})

        def moved(turn):
            raise tp.RecordMoved("moved")
        said = self.run_pass(moved)
        self.assertIn("#5 verify-task-completion 0 s record-moved", said)
        self.assertEqual(said.count("Steps pass"), 1)

    def test_lost_journal_appends_are_counted_in_the_one_line_and_not_said_per_retry(self):
        self.tasks(**{"5": "verify-task-completion"})
        self.store.append = Mock(side_effect=Conflict("moved"))
        said = self.run_pass(self.slow(1, dict(completionCheck=dict(next="complete"))))
        self.assertIn("#5 verify-task-completion 1 s conflict", said)
        self.assertIn("journal append lost after %d tries" % tp.RECORD_TRIES, said)
        self.assertEqual(said.count("Steps pass"), 1)

    def test_the_wait_for_the_write_lock_is_reported_apart_from_the_work(self):
        self.tasks(**{"5": "verify-task-completion"})
        said = self.run_pass(self.slow(20), lock=Held(self.clock, 40))
        self.assertIn("#5 verify-task-completion 20 s unchanged", said)
        self.assertIn("waited 40 s for the pull request write lock (held by another lane)", said)

    def test_a_quick_pass_that_served_everything_says_nothing(self):
        self.tasks(**{"5": "verify-task-completion", "6": "publish-task-pr"})
        self.assertEqual(self.run_pass(self.slow(2, dict(completionCheck=dict(next="complete")))), "")

    def test_the_journal_is_the_same_whether_or_not_the_pass_was_slow(self):
        results = []
        for seconds in (1, 90):
            self.store = MemoryStore()
            self.store.state.update(owner=dict(machine="m"), project="o/r", tasks={})
            self.tasks(**{"5": "verify-task-completion", "6": "publish-task-pr"})
            said = self.run_pass(self.slow(seconds, dict(completionCheck=dict(next="complete"))))
            results.append((json.dumps(self.store.state, sort_keys=True), self.store.tip, bool(said)))
        self.assertEqual(results[0][:2], results[1][:2])
        self.assertEqual([r[2] for r in results], [False, True])


class ReportingNeverAltersAPassTests(unittest.TestCase):
    """Reporting is fail-safe, and ordinary contention and an unchanged state do not fill the log."""
    setUp, tasks, slow = StepsPassTests.setUp, StepsPassTests.tasks, StepsPassTests.slow

    def job(self):
        job = tp.TaskPublication(self.cfg, self.store, lambda: True, lane="steps")
        self.addCleanup(job.close)
        job.clock = self.clock
        return job

    def advance(self, job, step):
        log = io.StringIO()
        with patch.object(job, "_changes", side_effect=step), patch("sys.stderr", log), patch.object(tp.time, "sleep"):
            job.advance()
        return log.getvalue()

    def lane_of_failing_on_the_last_task(self):
        real = tp.lane_of

        def lane_of(task):
            if task.get("boom"):
                raise RuntimeError("reporting broke")
            return real(task)
        return patch.object(tp, "lane_of", lane_of)

    def three(self):
        self.tasks(**{"5": "verify-task-completion", "6": "publish-task-pr", "7": "publish-task-pr"})
        self.store.state["tasks"]["7"]["boom"] = True

    def test_reporting_that_fails_where_the_journal_owner_changed_still_ends_the_pass_there(self):
        self.three()
        seen = []

        def step(turn):
            seen.append(turn.key)
            self.store.state["owner"] = dict(machine="other")
        job = self.job()
        with patch.object(job, "_task_fault") as fault, patch.object(tp, "FRESH_AFTER", -1), self.lane_of_failing_on_the_last_task():
            self.advance(job, step)
        self.assertEqual(seen, ["5"])
        fault.assert_not_called()

    def test_reporting_that_fails_where_a_restart_waits_still_returns_from_the_pass(self):
        self.three()
        seen = []
        job = self.job()
        job.restarting = lambda: len(seen) >= 1
        with self.lane_of_failing_on_the_last_task():
            self.advance(job, lambda turn: seen.append(turn.key))
        self.assertEqual(seen, ["5"])

    def test_a_line_that_cannot_be_written_does_not_replace_what_the_pass_raised(self):
        self.tasks(**{"5": "verify-task-completion", "6": "publish-task-pr"})
        calls = []

        def restarting():
            calls.append(1)
            if len(calls) > 1:
                raise RuntimeError("own")
            return False
        job = self.job()
        job.restarting = restarting

        class Broken:
            def write(self, text):
                raise OSError("closed")

            def flush(self):
                raise OSError("closed")
        with patch.object(job, "_changes", side_effect=self.slow(20)), patch("sys.stderr", Broken()), \
                self.assertRaisesRegex(RuntimeError, "own"):
            job.advance()

    def test_appends_that_landed_on_a_retry_do_not_make_a_line(self):
        self.tasks(**{"5": "verify-task-completion"})
        real, tries = self.store.append, []

        def append(tip, live):
            tries.append(1)
            if len(tries) <= 2:
                raise Conflict("moved")
            return real(tip, live)
        self.store.append = append
        self.assertEqual(self.advance(self.job(), self.slow(2, dict(completionCheck=dict(next="complete")))), "")

    def test_retries_are_counted_in_a_line_a_slow_pass_makes_anyway(self):
        self.tasks(**{"5": "verify-task-completion"})
        real, tries = self.store.append, []

        def append(tip, live):
            tries.append(1)
            if len(tries) <= 2:
                raise Conflict("moved")
            return real(tip, live)
        self.store.append = append
        said = self.advance(self.job(), self.slow(30, dict(completionCheck=dict(next="complete"))))
        self.assertIn("2 journal append retries", said)
        self.assertNotIn("lost", said)

    def test_the_same_line_is_said_once_in_five_minutes_and_again_after(self):
        self.tasks(**{"5": "verify-task-completion"})
        job = self.job()
        first = self.advance(job, self.slow(30))
        self.clock.now += 60
        again = self.advance(job, self.slow(31))
        self.clock.now += 300
        later = self.advance(job, self.slow(32))
        self.assertTrue(first and later)
        self.assertEqual(again, "")


class ReportingAddsNothingTests(unittest.TestCase):
    setUp, tasks, slow = StepsPassTests.setUp, StepsPassTests.tasks, StepsPassTests.slow
    job, advance = ReportingNeverAltersAPassTests.job, ReportingNeverAltersAPassTests.advance

    def served(self, report, broken_clock=False):
        self.store = MemoryStore()
        self.store.state.update(owner=dict(machine="m"), project="o/r", tasks={})
        self.tasks(**{"5": "verify-task-completion", "6": "development", "7": "publish-task-pr"})
        self.store.state["tasks"]["6"]["launchAdmission"] = "not a record"
        job, seen = self.job(), []
        if broken_clock:
            job.clock = Mock(side_effect=RuntimeError("clock"))
        with patch.object(tp, "PassReport", report):
            self.advance(job, lambda turn: seen.append(turn.key) or dict(completionCheck=dict(next="complete")))
        return seen, json.dumps(self.store.state, sort_keys=True)

    def test_a_row_whose_lane_cannot_be_decided_leaves_the_later_tasks_served_and_the_record_as_without_reporting(self):
        with_report = self.served(tp.PassReport)
        without = self.served(Mock(return_value=None))
        self.assertEqual(without[0], ["5", "7"])
        self.assertEqual(with_report, without)

    def test_a_clock_that_fails_changes_nothing_that_is_served_or_recorded(self):
        self.assertEqual(self.served(tp.PassReport, broken_clock=True), self.served(Mock(return_value=None)))

    def test_a_line_that_changed_only_in_a_coarse_bucket_of_seconds_is_said_and_one_that_did_not_is_not(self):
        self.tasks(**{"5": "verify-task-completion"})
        job = self.job()
        self.advance(job, self.slow(12))
        self.clock.now += 10
        close = self.advance(job, self.slow(13))
        self.clock.now += 10
        far = self.advance(job, self.slow(40))
        self.assertEqual(close, "")
        self.assertIn("40 s", far)

    def test_a_line_that_changed_only_in_its_stage_is_said(self):
        self.tasks(**{"5": "verify-task-completion"})
        job = self.job()
        self.advance(job, self.slow(30))
        self.tasks(**{"5": "publish-task-pr"})
        self.assertIn("publish-task-pr", self.advance(job, self.slow(30)))


if __name__ == "__main__":
    unittest.main()
