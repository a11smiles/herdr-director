"""A Task waits while its Requirement or Feature is blocked by one that is not delivered (runtime/ancestor_blockers)."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import datetime
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime import ancestor_blockers as ancestors, iteration_limits as limits, tracker
from kit.runtime.broker_cli import BrokerRuntime
from kit.runtime.dispatch import Refused

SLUG = "example/project"
API = "https://api.github.com/repos/" + SLUG + "/issues/%d"


class Board:
    """A tracker the tests describe in a few lines: {number: record}, read the way the GitHub CLI would answer."""

    def __init__(self):
        self.issues, self.merged, self.reads = {}, set(), []

    def add(self, number, kind, parent=None, state="open", labels=(), blocked_by=()):
        self.issues[number] = dict(number=number, type=kind, parent=parent, state=state, labels=list(labels), blocked_by=list(blocked_by))
        return self

    def record(self, number):
        found = self.issues[number]
        parent = found["parent"]
        return dict(number=number, state=found["state"], url=API % number, type=dict(name=found["type"]),
                    parent_issue_url=API % parent if parent else None, labels=[dict(name=name) for name in found["labels"]])

    def read(self, argv):
        self.reads.append(tuple(argv))
        path = argv[-1].split("?")[0]
        number = int(path.split("/")[4])
        if path.endswith("/dependencies/blocked_by"):
            return [[self.record(other) for other in self.issues[number]["blocked_by"]]]
        if path.endswith("/sub_issues"):
            return [[self.record(other) for other in sorted(self.issues) if self.issues[other]["parent"] == number]]
        return self.record(number)

    def pass_(self, mode="order", **options):
        binding = dict(slug=SLUG, project=dict(labels=dict(debt="debt", question="question")))
        return ancestors.Pass(binding, read=self.read, mode=mode, delivered=lambda row: row["number"] in self.merged,
                              out=options.pop("out", lambda text: None), **options)


def two_requirements(board):
    """Feature #100 holds Requirement #200 (Task #1) and Requirement #201 (Tasks #301, #302); #200 waits on #201."""
    board.add(100, "Feature").add(200, "Requirement", 100, blocked_by=[201]).add(201, "Requirement", 100)
    board.add(1, "Task", 200).add(301, "Task", 201).add(302, "Task", 201)
    board.merged.add(302)
    return board


class RequirementRuleTests(unittest.TestCase):
    def test_a_task_waits_for_the_tasks_of_the_requirement_that_blocks_its_requirement(self):
        board = two_requirements(Board())
        found = board.pass_()
        self.assertEqual(found.requirement_reason(1), "Requirement #200 is blocked by Requirement #201: Tasks #301 not merged")
        self.assertEqual(found.reason(1), "Requirement #200 is blocked by Requirement #201: Tasks #301 not merged")
        board.merged.add(301)
        self.assertEqual(board.pass_().requirement_reason(1), "")
        board.merged.discard(301)
        board.issues[201]["state"] = "closed"
        self.assertEqual(board.pass_().requirement_reason(1), "")

    def test_a_requirement_with_no_tasks_counts_only_when_closed_and_a_bug_blocks_like_a_requirement(self):
        board = Board().add(100, "Feature").add(200, "Bug", 100, blocked_by=[201]).add(201, "Requirement", 100).add(1, "Task", 200)
        self.assertEqual(board.pass_().requirement_reason(1), "Bug #200 is blocked by Requirement #201: it has no Tasks and is not closed")
        board.issues[201]["state"] = "closed"
        self.assertEqual(board.pass_().requirement_reason(1), "")

    def test_a_blocker_that_is_not_a_requirement_or_a_question_does_not_hold_the_requirement(self):
        board = two_requirements(Board())
        board.add(7, "Question", 200, labels=["question"]).issues[200]["blocked_by"] = [7]
        self.assertEqual(board.pass_().requirement_reason(1), "")


class FeatureRuleTests(unittest.TestCase):
    def features(self):
        """Feature #100 is blocked by Feature #110, whose Requirement #210 is planned work and #211 is debt."""
        board = Board().add(100, "Feature", blocked_by=[110]).add(110, "Feature")
        board.add(200, "Requirement", 100).add(1, "Task", 200)
        board.add(210, "Requirement", 110).add(211, "Requirement", 110, labels=["debt"])
        board.add(310, "Task", 210).add(311, "Task", 211)
        return board

    def test_each_mode_holds_a_task_by_what_the_blocking_feature_still_owes(self):
        board = self.features()
        for mode, planned, debt_only, empty in [("order", "", "", ""),
                                                ("planned", "Requirements #210 not delivered", "", ""),
                                                ("all", "Requirements #210, #211 not delivered", "Requirements #211 not delivered",
                                                 "it is open with no Requirements")]:
            with self.subTest(mode=mode):
                reason = lambda: board.pass_(mode).feature_reason(1)
                expect = lambda why: "Feature #100 is blocked by Feature #110: %s (featureBlockers=%s)" % (why, mode) if why else ""
                self.assertEqual(reason(), expect(planned))
                board.issues[210]["state"] = "closed"
                self.assertEqual(reason(), expect(debt_only))
                board.issues[211]["state"] = "closed"
                self.assertEqual(reason(), "")
                for number in (210, 211):
                    board.issues[number]["parent"] = None
                self.assertEqual(reason(), expect(empty))
                for number in (210, 211):
                    board.issues[number].update(parent=110, state="open")

    def test_a_requirement_whose_tasks_are_all_merged_is_delivered_for_the_feature(self):
        board = self.features()
        board.merged.update({310, 311})
        for mode in ("planned", "all"):
            self.assertEqual(board.pass_(mode).feature_reason(1), "")

    def test_a_feature_blocked_by_a_blocked_feature_is_blocked_and_a_cycle_ends(self):
        board = self.features()
        board.add(120, "Feature", blocked_by=[100])
        board.issues[110]["blocked_by"] = [120]
        board.issues[210]["state"] = board.issues[211]["state"] = "closed"
        board.merged.update({310, 311})
        board.add(220, "Requirement", 120).add(320, "Task", 220)
        found = board.pass_("planned").feature_reason(1)
        self.assertEqual(found, "Feature #100 is blocked by Feature #110, which waits: Feature #110 is blocked by Feature #120: "
                                "Requirements #220 not delivered (featureBlockers=planned)")
        board.merged.update({320, 1})
        self.assertEqual(board.pass_("planned").feature_reason(1), "")

    def test_a_task_waits_by_the_requirement_rule_before_the_feature_rule(self):
        board = two_requirements(Board())
        board.issues[100]["blocked_by"] = [110]
        board.add(110, "Feature").add(210, "Requirement", 110)
        self.assertIn("Requirement #200 is blocked by", board.pass_("all").reason(1))
        board.issues[200]["blocked_by"] = []
        self.assertIn("Feature #100 is blocked by Feature #110", board.pass_("all").reason(1))
        self.assertEqual(board.pass_("order").reason(1), "")


class PassTests(unittest.TestCase):
    def test_each_requirement_and_feature_is_read_once_for_a_pass_however_many_tasks_ask(self):
        board = two_requirements(Board())
        board.add(2, "Task", 200).add(3, "Task", 200)
        found = board.pass_()
        for task in (1, 2, 3, 1):
            found.reason(task)
        self.assertEqual(len([read for read in board.reads if read[-1].split("?")[0].endswith("/issues/200")]), 1)
        self.assertEqual(len([read for read in board.reads if "/issues/201/sub_issues" in read[-1]]), 1)
        self.assertEqual(len([read for read in board.reads if "/issues/200/dependencies" in read[-1]]), 1)

    def test_a_pass_that_selection_began_is_the_one_a_check_uses_until_it_is_old(self):
        binding = dict(slug=SLUG, project=dict(labels={}))
        first = ancestors.begin_pass(binding, {5: 200})
        self.assertIs(ancestors.current(binding), first)
        first.born -= ancestors.TTL + 1
        self.assertIsNot(ancestors.current(binding), first)

    def test_a_failed_read_leaves_the_task_not_startable_and_is_said_once_for_the_pass(self):
        board = two_requirements(Board())
        board.add(2, "Task", 200)
        said = []
        found = board.pass_("all", out=said.append)
        broken = Mock(side_effect=Refused("GitHub Project inventory unavailable"))
        found.read = broken
        self.assertEqual(found.reason(1), "not startable: cannot verify ancestor blockers")
        self.assertEqual(found.reason(2), "not startable: cannot verify ancestor blockers")
        self.assertEqual(len(said), 1)
        self.assertIn("GitHub Project inventory unavailable", said[0])
        self.assertEqual(broken.call_count, 2)  # the node read of #1 and of #2, each failed once

    def test_a_blocker_of_no_known_type_cannot_be_judged(self):
        board = two_requirements(Board())
        board.issues[201]["type"] = None
        board.record = lambda number, make=board.record: dict(make(number), type=None) if number == 201 else make(number)
        self.assertEqual(board.pass_().reason(1), ancestors.UNVERIFIED)


class ReadinessTests(unittest.TestCase):
    ready = Mock(returncode=0, stdout=b"Ready: every checked condition holds.\n")

    def readiness(self, **options):
        with tempfile.TemporaryDirectory() as root, patch.object(tracker.subprocess, "run", return_value=self.ready):
            return tracker.task_readiness(root, 7, **options)

    def test_a_task_under_work_is_never_stopped_and_a_task_being_selected_waits(self):
        boom = Mock(return_value="Requirement #200 is blocked by Requirement #201: Tasks #301 not merged")
        self.assertTrue(self.readiness(ancestor_reason=boom)["ready"])
        boom.assert_not_called()
        held = self.readiness(ancestors=True, ancestor_reason=boom)
        self.assertFalse(held["ready"])
        self.assertEqual(held["gaps"], [dict(issue=7, reason=boom.return_value, ancestor=True)])
        with patch.object(tracker, "task_readiness", return_value=dict(gaps=[])) as measure:
            tracker.started_gaps("/root", 7)
        self.assertNotIn("ancestors", measure.call_args.kwargs)

    def test_selection_passes_over_a_task_that_only_waits_on_an_ancestor(self):
        held = dict(ready=False, gaps=[dict(issue=7, reason="Feature #1 is blocked by Feature #2: x", ancestor=True)])
        with patch.object(tracker, "task_readiness", return_value=held):
            self.assertFalse(tracker.ready_in_checkout("/root", 7))
        self.assertIn(("/root", 7), tracker.ANCESTOR_ONLY)
        self.assertIn("Feature #1 is blocked by Feature #2", tracker.unready_words("/root", 7))
        other = dict(ready=False, gaps=[dict(issue=7, reason="Condition 5 failed: x"), *held["gaps"]])
        with patch.object(tracker, "task_readiness", return_value=other):
            tracker.ready_in_checkout("/root", 7)
        self.assertNotIn(("/root", 7), tracker.ANCESTOR_ONLY)


def broker_file(home, **tracker_settings):
    folder = Path(home) / ".process/brokers"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / (hashlib.sha256(SLUG.encode()).hexdigest() + ".json")).write_text(json.dumps(dict(project=SLUG, tracker=tracker_settings)))


class SettingTests(unittest.TestCase):
    def test_the_project_wins_over_the_machine_which_wins_over_the_kit_default(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as home:
            (Path(root) / ".process").mkdir()
            binding = dict(slug=SLUG, root=root)
            project = lambda **settings: (Path(root) / ".process/project.json").write_text(json.dumps(dict(tracker=settings)))
            project()
            self.assertEqual(limits.feature_mode(binding, {}, home), "order")
            broker_file(home, featureBlockers="planned")
            self.assertEqual(limits.feature_mode(binding, {}, home), "planned")
            self.assertEqual(limits.feature_mode(binding, {limits.ENVIRONMENT: '{"featureBlockers":"all"}'}, home), "all")
            project(featureBlockers="order")
            self.assertEqual(limits.feature_mode(binding, {limits.ENVIRONMENT: '{"featureBlockers":"all"}'}, home), "order")
            project(featureBlockers="sometimes")
            with self.assertRaisesRegex(limits.LimitError, "tracker.featureBlockers is 'sometimes' in the project file"):
                limits.feature_mode(binding, {}, home)

    def test_a_broker_hands_the_mode_down_with_the_limits_and_a_wrong_mode_is_refused(self):
        cfg = dict(project=SLUG, tracker=dict(iterationTaskCap=200, featureBlockers="all"))
        value = limits.environment_value(cfg)
        self.assertEqual(json.loads(value), dict(iterationTaskCap=200, featureBlockers="all"))
        self.assertEqual(limits.from_environment({limits.ENVIRONMENT: value})["featureBlockers"], "all")
        with patch.dict("os.environ", {}, clear=False):
            BrokerRuntime.hand_down_iteration_limits(cfg)
            self.assertEqual(limits.from_environment()["featureBlockers"], "all")
        self.assertEqual(limits.kit_defaults(), dict(iterationRequirementCap=15, iterationTaskCap=150))
        with self.assertRaisesRegex(limits.LimitError, "tracker.featureBlockers is 3 in here"):
            limits.owner_limits(dict(featureBlockers=3), "here")


class ReportTests(unittest.TestCase):
    def read_report(self, **options):
        board = two_requirements(Board())
        board.issues[100]["blocked_by"] = [110]
        board.add(110, "Feature").add(210, "Requirement", 110).add(2, "Task", 210).add(4, "Task", 200)
        iterations = [dict(id="A", title="MVP1", startDate="2026-12-07", duration=14),
                      dict(id="B", title="MVP2", startDate="2026-12-21", duration=14),
                      dict(id="C", title="MVP3", startDate="2027-01-04", duration=14)]
        placed = {1: ("A", "Todo", 0), 4: ("A", "In Progress", 0), 301: ("B", "Planned", 0), 2: ("C", "Todo", 0), 302: ("B", "Not Ready", 1)}
        rows = [dict(content=dict(number=number, state="OPEN", issueType=dict(name="Task"),
                                  closedByPullRequestsReferences=dict(totalCount=placed[number][2]),
                                  parent=dict(number=board.issues[number]["parent"], repository=dict(nameWithOwner=SLUG))),
                     iteration=dict(iterationId=placed[number][0]), status=dict(name=placed[number][1])) for number in placed]
        said = []
        with patch.object(tracker, "project_items", return_value=("P", 5, rows, dict(configuration=dict(iterations=iterations[1:], completedIterations=iterations[:1])))):
            result = ancestors.report(dict(slug=SLUG, project=dict(tracker={}, labels=dict(debt="debt", question="question"))),
                                      read=board.read, make=lambda binding, **found: board.pass_(parents=found["parents"]), out=said.append, **options)
        return result["iterations"], said

    def test_the_report_groups_by_iteration_from_the_earliest_and_counts_only_tasks_not_started(self):
        found, said = self.read_report()
        self.assertEqual([item["iteration"] for item in found], ["MVP1", "MVP2", "MVP3"])
        first, second, third = found
        self.assertEqual((first["openTasks"], first["started"], first["notStarted"]), (2, 1, 1))
        self.assertEqual([entry["issue"] for entry in first["requirement"]["examples"]], [1])
        self.assertEqual(first["startable"], dict(order=0, planned=0, all=0))
        self.assertEqual((second["started"], second["notStarted"]), (1, 1))
        self.assertEqual(second["startable"], dict(order=1, planned=0, all=0))
        self.assertEqual((third["requirement"]["count"], third["planned"]["count"], third["unverifiable"]["count"]), (0, 0, 0))
        self.assertEqual(third["startable"], dict(order=1, planned=1, all=1))
        self.assertIn("  startable now: order 1 of 1; planned 0 of 1; all 0 of 1", said)

    def test_the_report_can_be_narrowed_to_named_iterations(self):
        found, _ = self.read_report(iterations=["MVP2"])
        self.assertEqual([item["iteration"] for item in found], ["MVP2"])
        with self.assertRaisesRegex(Refused, "no such iteration: MVP9"):
            self.read_report(iterations=["MVP9"])


if __name__ == "__main__":
    unittest.main()
