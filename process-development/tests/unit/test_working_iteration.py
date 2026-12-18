from datetime import date
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime.director_channel import DirectorChannel
from kit.runtime.iteration import check_iteration
from kit.runtime import scope_intake
from kit.runtime.tracker import Refused, earlier_iterations, open_iteration_report, working_iterations


def task(number, iteration, status="Todo", *, state="OPEN", kind="Task"):
    return dict(content=dict(number=number, state=state, issueType=dict(name=kind)), status=dict(name=status),
                iteration=dict(iterationId=iteration) if iteration else None)


class WorkingIterationTests(unittest.TestCase):
    def setUp(self):
        self.binding = dict(slug="o/r", root="/root", project=dict(tracker=dict(doneStatus="Done"), train=dict(mergedStatus="Merged")))
        self.config = dict(iterations=[dict(id="M2", title="MVP2", startDate="2026-12-14", duration=14),
                                       dict(id="S0", title="S0", startDate="2026-12-28", duration=14)],
                           completedIterations=[dict(id="M1", title="MVP1", startDate="2026-11-30", duration=14)])
        self.today = date(2026, 12, 18)

    def test_the_earliest_started_iteration_with_an_unfinished_task_is_worked_before_todays(self):
        def order(rows, **options):
            return working_iterations(self.binding, self.config, rows, self.today, **options)
        self.assertEqual(order([task(1, "M1", "Not Ready"), task(2, "M2"), task(3, "S0")]), ["M1", "M2"])
        self.assertEqual(order([task(1, "M1"), task(2, "M2", "In Progress")], selected="MVP2"), ["M2"])
        finished = [task(1, "M1", "Done"), task(2, "M1", "Merged"), task(3, "M1", state="CLOSED"),
                    task(4, "M1", kind="Requirement"), task(5, None)]
        self.assertEqual(order(finished), ["M2"])
        self.assertEqual(order([]), ["M2"])

    def test_a_day_in_no_iteration_works_what_is_left_and_an_ambiguous_calendar_is_refused(self):
        def order(rows, today, **options):
            return working_iterations(self.binding, self.config, rows, today, **options)
        self.config["iterations"][1]["startDate"] = "2027-01-11"
        gap = date(2027, 1, 3)
        self.assertEqual(order([task(1, "M1"), task(2, "M2")], gap), ["M1", "M2"])
        for rows, day, options in (([], gap, {}), ([task(1, "M1")], self.today, dict(selected="Other")),
                                   ([task(1, "M1")], date(2026, 11, 1), {})):
            with self.subTest(day=day, options=options), self.assertRaisesRegex(Refused, "no unique current Project iteration"):
                order(rows, day, **options)
        self.config["iterations"].append(dict(id="X", title="Overlap", startDate="2026-12-15", duration=7))
        with self.assertRaisesRegex(Refused, "no unique current Project iteration"):
            order([task(1, "M1")], self.today)
        self.config["iterations"][0]["duration"] = 0
        with self.assertRaisesRegex(Refused, "iteration duration"):
            order([], self.today)

    def test_the_log_names_each_task_that_holds_an_earlier_iteration_open_and_why(self):
        rows = [task(412, "M1", "Not Ready"), task(339, "M1"), task(340, "M1"), task(341, "M1", "Planned"), task(342, "M1", "Done"),
                task(157, "M2", "In Progress")]
        earlier = earlier_iterations(self.binding, self.config, rows, ["M1", "M2"], self.today)
        self.assertEqual(earlier, [dict(iteration="M1", title="MVP1", tasks=[
            dict(issue=339, status="Todo"), dict(issue=340, status="Todo"), dict(issue=341, status="Planned"),
            dict(issue=412, status="Not Ready")])])
        gaps = {339: ["Condition 2 failed: open Questions #9"], 340: []}.get
        lines = open_iteration_report(earlier, 157, {341}, gaps, limit=3)
        self.assertEqual(lines, ["Iteration MVP1 still open: #339 Condition 2 failed: open Questions #9; #340 ready by its own check, "
                                 "waiting for a review, an owner decision or a free file; #341 under work; and 1 more"])
        self.assertEqual(open_iteration_report(earlier, None, set(), lambda issue: [])[0].split("; ")[-1], "#412 status Not Ready")
        self.assertEqual(open_iteration_report(earlier, 339, set(), gaps), [])

    def test_the_director_reports_an_open_earlier_iteration_once_until_it_changes(self):
        channel = DirectorChannel.__new__(DirectorChannel)
        binding = dict(self.binding)
        queue = dict(earlier=[dict(iteration="M1", title="MVP1", tasks=[dict(issue=339, status="Todo"), dict(issue=412, status="Not Ready")])])
        measured = dict(gaps=[dict(issue=339, reason="Condition 3 failed: blocked")])
        with patch("kit.runtime.director_channel.task_readiness", return_value=measured) as ready, \
                patch("sys.stderr") as log:
            channel.report_open_iterations(binding, queue, dict(next="dispatch", issue=158), set())
            channel.report_open_iterations(binding, queue, dict(next="dispatch", issue=158), set())
            channel.report_open_iterations(binding, {}, dict(next="dispatch", issue=158), set())
            channel.report_open_iterations(binding, queue, dict(next="dispatch", issue=339), set())
        written = "".join(call.args[0] for call in log.write.call_args_list)
        self.assertEqual(written, "Iteration MVP1 still open: #339 Condition 3 failed: blocked; #412 status Not Ready\n")
        self.assertEqual(ready.call_count, 1)
        self.assertFalse(ready.call_args.kwargs["assign"]("/root", 339))

    def test_a_task_under_work_in_a_later_iteration_is_admitted_when_no_iteration_is_named(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / ".process").mkdir()
            (root / ".process/project.json").write_text(json.dumps(dict(director=dict(settings={}))))
            binding = dict(slug="o/r", root=str(root), project=dict(tracker=dict(kind="github-project", owner="o", number=5)))
            read = Mock(side_effect=AssertionError("an unnamed iteration never reads the tracker to hold a launch"))
            with patch.dict(os.environ, DIRECTOR_SETTINGS_DIR=str(root)):
                for issue in (157, 159, 160):
                    self.assertIsNone(check_iteration(binding, issue, read=read))
            read.assert_not_called()


class BlockerFirstTests(unittest.TestCase):
    def test_only_open_tasks_of_this_repository_count_as_blockers(self):
        binding = dict(slug="O/R")
        edges = [dict(repository="o/r", number=7, state="open", type="Task"), dict(repository="o/r", number=8, state="closed", type="Task"),
                 dict(repository="o/r", number=9, state="open", type="Question"), dict(repository="x/y", number=10, state="open", type="Task")]
        report = Mock(return_value=dict(relationships=edges))
        self.assertEqual(scope_intake.open_blockers(binding, 5, report=report), [7])
        report.assert_called_once_with(binding, 5)
        self.assertEqual(scope_intake.open_blockers(binding, 5, report=Mock(side_effect=Refused("unreadable"))), [])

    def test_a_blocked_task_puts_its_blocker_first_even_from_a_later_iteration_or_the_backlog(self):
        blocked, queued, backlog = dict(issue=5, status="Todo"), dict(issue=6, status="Todo"), dict(issue=7, status="Todo", iteration=None)
        chain = {5: [8, 9, 7], 7: [6, 5]}
        def context(**fields):
            return scope_intake._Intake(binding=dict(slug="o/r"), queue=dict(issues=[blocked, queued], others=[backlog]), claimed={8},
                                        pending=[], blockers=lambda binding, issue: chain.get(issue, []), **fields)
        registered = dict(next="dispatch", issue=6)
        ctx = context(unready=[5])
        def consider(ctx, row):
            if row["issue"] == 7:
                ctx.unready.append(7)
                return None
            return registered
        seen = {5}
        with patch.object(scope_intake, "consider_row", side_effect=consider) as considered:
            self.assertEqual(scope_intake.work_blockers(ctx, blocked, seen), registered)
        self.assertEqual([call.args[1]["issue"] for call in considered.call_args_list], [7, 6])
        self.assertEqual(seen, {5, 6, 7})
        with patch.object(scope_intake, "consider_row") as considered:
            self.assertIsNone(scope_intake.work_blockers(context(unready=[]), blocked, {5}))
            self.assertIsNone(scope_intake.work_blockers(scope_intake._Intake(unready=[5], pending=[]), blocked, {5}))
            reviewed = context(unready=[])
            reviewed.pending.append(dict(issue=5, next="correct-task-readiness"))
            considered.return_value = registered
            self.assertEqual(scope_intake.work_blockers(reviewed, blocked, {5}), registered)
        self.assertEqual(considered.call_args.args[1], backlog)
