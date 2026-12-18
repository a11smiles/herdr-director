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
from kit.runtime.review_repair import RepairCriteriaMissing
from kit.runtime.scope_reconciliation import number_criteria, numbered_body
from test_effects import MemoryStore, intake_context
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


UNNUMBERED = "### Outcome\n\nOne rule.\n\n### Acceptance criteria\n\n- [ ] Tests show the rule.\n- [ ] 7. The example passes.\n\n### Context\n\n- [ ] not a criterion\n"
NUMBERED = UNNUMBERED.replace("- [ ] Tests", "- [ ] 1. Tests").replace("- [ ] 7. The", "- [ ] 2. The")


class DescriptionRepairTests(unittest.TestCase):
    def test_unnumbered_criteria_are_numbered_in_written_order_and_validated_ones_are_left_alone(self):
        self.assertEqual(numbered_body(UNNUMBERED), NUMBERED)
        self.assertEqual(numbered_body(NUMBERED), NUMBERED)
        self.assertEqual(numbered_body(UNNUMBERED.replace("\n", "\r\n")), NUMBERED.replace("\n", "\r\n"))
        for name, body in (("no criteria section", "### Outcome\n- [ ] Something\n"), ("no criterion", "### Acceptance criteria\n\nNone yet.\n"),
                           ("a ticked box", UNNUMBERED.replace("- [ ] Tests", "- [x] Tests")),
                           ("recorded QA evidence", UNNUMBERED + "<!-- criteria-ledger {} -->\n")):
            with self.subTest(name):
                self.assertIsNone(numbered_body(body))

    def test_the_numbered_description_goes_through_the_registered_writer_only_when_it_changes(self):
        binding = dict(slug="o/r")
        def issue(body, **fields):
            return dict(dict(number=480, state="open", body=body), **fields)
        read, write = Mock(return_value=issue(UNNUMBERED)), Mock()
        self.assertTrue(number_criteria(binding, 480, read=read, write=write, head=lambda found: "head"))
        self.assertEqual(write.call_args.args[:4], (binding, 480, NUMBERED, "head"))
        write.call_args.args[4]()
        read.return_value = issue("moved")
        with self.assertRaisesRegex(Refused, "body changed"):
            write.call_args.args[4]()
        for name, answer in (("already numbered", issue(NUMBERED)), ("closed", issue(UNNUMBERED, state="closed")),
                             ("another issue", issue(UNNUMBERED, number=9))):
            with self.subTest(name):
                write.reset_mock()
                self.assertFalse(number_criteria(binding, 480, read=Mock(return_value=answer), write=write, head=lambda found: "head"))
                write.assert_not_called()
        refused = Mock(side_effect=Refused("writer refused"))
        self.assertFalse(number_criteria(binding, 480, read=Mock(return_value=issue(UNNUMBERED)), write=refused, head=lambda found: "head"))


class WorkedNotSkippedTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = folder.name
        self.store = MemoryStore()
        self.store.state.update(owner=dict(machine="m"), scopeIntake=dict(issue=10, since="2026-12-01T00:00:00+00:00"))
        self.task = dict(createdAt="2026-12-02T00:00:00Z", closedByPullRequestsReferences=dict(totalCount=0), body="")

    def ctx(self, rows, **options):
        options.setdefault("ready", lambda *_: True)
        return intake_context(dict(machine="m", witness=self.root + "/head"), self.store, dict(slug="r", root=self.root, project={}),
                              dict(iteration="M1", titles=dict(M1="MVP1"), issues=rows), [], 1, lambda: True, **options)

    def test_a_description_in_the_wrong_form_is_repaired_and_the_task_started(self):
        row = dict(issue=480, parent=479, status="Todo")
        reads = []
        def observe(binding, item):
            reads.append(item["issue"])
            if len(reads) == 1:
                raise RepairCriteriaMissing("scope registration needs each written criterion in numbered order")
            return dict(self.task), ["One result"]
        ctx = self.ctx([row], observe=observe)
        ctx.repair = Mock(return_value=True)
        result = scope_intake.consider_row(ctx, row)
        self.assertEqual((result["next"], result["issue"]), ("dispatch", 480))
        ctx.repair.assert_called_once_with(ctx.binding, 480, "scope registration needs each written criterion in numbered order")
        missing = Mock(side_effect=RepairCriteriaMissing("scope registration needs each written criterion in numbered order"))
        for repair in (None, Mock(return_value=False)):
            ctx = self.ctx([dict(row, issue=481)], observe=missing)
            ctx.repair = repair
            self.assertIsNone(scope_intake.consider_row(ctx, dict(row, issue=481)))
            self.assertEqual((ctx.unready, ctx.passed), ([481], [(481, "scope registration needs each written criterion in numbered order")]))

    def test_a_task_returned_as_not_ready_without_a_pull_request_is_started_by_its_team(self):
        row = dict(issue=41, parent=9, status="Not Ready")
        inspect = Mock(side_effect=AssertionError("a Task with no pull request has no delivery history to reconcile"))
        ctx = self.ctx([row], observe=lambda binding, item: (dict(self.task), ["One result"]), inspect=inspect)
        result = scope_intake.consider_row(ctx, row)
        self.assertEqual((result["next"], result["issue"], self.store.state["tasks"]["41"]["criteria"]), ("dispatch", 41, ["One result"]))
        self.assertEqual((ctx.legacy, ctx.passed), ([], []))
        # a Task whose team is already seated is never the project's next choice: it is passed over unread
        seated = self.ctx([row], observe=Mock(side_effect=AssertionError("a seated Task is not read")))
        seated.seated = frozenset({41})
        self.assertIsNone(scope_intake.consider_row(seated, row))
        self.assertEqual(seated.passed, [(41, "its team is already at work")])

    def test_the_log_names_the_selected_task_its_route_and_each_task_passed_over_once(self):
        rows = [dict(issue=413, status="Not Ready", iteration="M1"), dict(issue=361, status="Planned", iteration="M1")]
        ctx = self.ctx(rows)
        ctx.queue["others"] = [dict(issue=600, status="Todo", iteration=None)]
        ctx.passes(413, "PR #440 waits for its owner (stage limit reached)")
        said = []
        result = dict(next="dispatch", issue=361)
        self.assertIs(scope_intake.selection_log(ctx, result, emit=said.append), result)
        scope_intake.selection_log(ctx, result, emit=said.append)
        self.assertEqual(said, ["Selected #361 from MVP1: dispatch", "Passed over #413: PR #440 waits for its owner (stage limit reached)"])
        scope_intake.selection_log(ctx, dict(next="dispatch", issue=600), emit=said.append)
        self.assertEqual(said[2], "Selected #600 from the backlog: dispatch")
        scope_intake.selection_log(ctx, dict(next="no-eligible-task", reason="nothing can start"), emit=said.append)
        self.assertEqual(said[4], "Selected nothing: no-eligible-task (nothing can start)")
        ctx.queue["filtered"] = True
        scope_intake.selection_log(ctx, result, emit=said.append)
        self.assertEqual(len(said), 6)
