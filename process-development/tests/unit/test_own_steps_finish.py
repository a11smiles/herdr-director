"""The steps the process takes itself finish within a few passes: a waiting Task is answered without a clone, a restart on
a new release leaves after the step in hand, the nearly finished are served first, and the broker's log is dated."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import io
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock, patch

from kit.runtime import broker_cli, task_publication as tp
from kit.runtime.plans import save_bytes
from kit.runtime.task_completion import complete_task

HEAD, OLD = "a" * 40, "9" * 40


class WaitingTaskTests(unittest.TestCase):
    def test_a_head_whose_hosted_checks_run_is_answered_without_cloning_the_default_branch(self):
        import json
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            storage = Path(tmp) / "qa"
            qa = dict(issue=7, head=HEAD, report="Passed", plan="p", criteria=[dict(criterion="Met", evidence="ok")])
            digest = save_bytes(storage, json.dumps(qa).encode())
            state = dict(tasks={"7": dict(publication=dict(pr=77, head=HEAD), qaReceipt="a", approvedPlan="p")},
                         actions={"a": dict(stage="qa", disposition="approved", assessment=digest)})
            binding = dict(branch="main", project=dict(tracker=dict(completion=dict(status="Complete", finished=["Complete"]),
                                                                   openStatuses=["In Progress"])))
            pull = dict(base="main", baseOid="b" * 40, state="OPEN", body="Passed", head=HEAD, unresolved=[],
                        pendingChecks=["verify"], reviewedHead=True, mergeable="MERGEABLE")
            source = dict(criteria=[dict(number=1, text="Met")], criterionProblems=[],
                          qaRecords={"1": dict(evidence=HEAD + " ok")})
            clone = Mock(side_effect=AssertionError("no clone while only the hosted checks run"))
            result = complete_task(binding, state, 7, storage, storage, Mock(), inspect=Mock(return_value=pull),
                                   evidence=Mock(return_value=source), checkout=clone,
                                   current_status=Mock(return_value="In Progress"))
            self.assertEqual(result, dict(next="await-task-checks", checks=["verify"], head=HEAD))


class OrderTests(unittest.TestCase):
    def test_the_nearly_finished_come_first_in_the_stage_they_are_in(self):
        waiting = dict(stage="verify-task-completion", completionCheck=dict(next="await-task-checks", head=HEAD),
                       publication=dict(head=HEAD))
        old = dict(waiting, completionCheck=dict(next="await-task-checks", head=OLD))
        rows = [("9", dict(stage="publish-task-pr")), ("5", dict(old)), ("8", dict(waiting)), ("7", dict(waiting))]
        self.assertEqual([key for key, _ in sorted(rows, key=tp.step_order)], ["7", "8", "5", "9"])


class RestartTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        from test_effects import MemoryStore
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.store = MemoryStore()
        self.store.state.update(owner=dict(machine="m"), project="o/r", tasks={})
        self.cfg = dict(machine="m", witness=scratch.name + "/head", worktree=scratch.name, targets={})
        for p in (patch.object(tp, "project_binding", return_value=dict(slug="o/r")), patch.object(tp, "advance_migrations"),
                  patch.object(tp, "link_task"), patch.object(tp, "check_iteration")):
            p.start()
            self.addCleanup(p.stop)

    def test_a_pass_ends_after_the_step_in_hand_when_a_restart_waits_for_it(self):
        self.store.state["tasks"] = {key: dict(stage="verify-task-completion", active=None) for key in ("5", "6", "7")}
        seen = []
        job = tp.TaskPublication(self.cfg, self.store, lambda: True, lane="steps")
        self.addCleanup(job.close)
        job.restarting = lambda: len(seen) >= 1
        with patch.object(job, "_changes", side_effect=lambda turn: seen.append(turn.key)):
            job.advance()
        self.assertEqual(seen, ["5"])

    def test_a_finished_step_is_recorded_after_other_writers_moved_the_journal_ten_times(self):
        from kit.runtime.journal import Conflict
        job = tp.TaskPublication(self.cfg, self.store, lambda: True, lane="steps")
        self.addCleanup(job.close)
        writes = []
        def append(tip, live):
            writes.append(tip)
            if len(writes) <= 10:
                raise Conflict("moved")
        job.store = Mock(append=append)
        turn = Mock(key="5", task=dict(), measured_tip=None, fence=lambda: ("tip", dict(tasks={"5": {}})))
        with patch.object(tp.time, "sleep") as pause:
            job._record(turn, dict(completionCheck=dict(next="complete")))
        self.assertEqual(len(writes), 11)
        self.assertEqual(pause.call_count, 10)

    def test_every_lane_of_the_broker_is_told_of_a_restart_that_waits(self):
        source = Path(broker_cli.__file__).read_text()
        self.assertIn("for lane in (self.publications,self.process_steps,self.process_starts):\n            lane.restarting", source)


class LogTests(unittest.TestCase):
    def test_each_line_of_the_log_starts_with_its_utc_time_however_it_was_written(self):
        out = io.StringIO()
        log = broker_cli.Stamped(out, clock=lambda: 3661.0)
        print("one", file=log)
        log.write("two ")
        log.write("three\nfour\n")
        self.assertEqual(out.getvalue(), "01:01:01Z one\n01:01:01Z two three\n01:01:01Z four\n")


if __name__ == "__main__":
    unittest.main()
