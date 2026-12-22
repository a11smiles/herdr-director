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
        self.assertIn("%d lost journal appends" % tp.RECORD_TRIES, said)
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


if __name__ == "__main__":
    unittest.main()
