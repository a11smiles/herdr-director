"""A Requirement's review gaps go to the step that can carry them out: a dependency-edge gap to the architect (never the analyst, never
counted against its turns), the daily bound counts one gap set at a time, a missing Task is filed from the reviewer's newTasks, and the
text of a complete Task is the analyst's to correct like any description."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import io
import unittest
from unittest.mock import Mock, patch

from kit.runtime import planning_filing, requirement_correction as rc, requirement_drive as drive
from kit.runtime.authority import canonical
from kit.runtime.correction_release import holds_nothing
from kit.runtime.dispatch import Refused
from kit.runtime.plans import save_bytes
from kit.runtime.requirement_review import evaluate
import test_requirement_correction as base
from test_requirement_dependency_items import DependencyItemCase, REASON

WRITABLE = "Criterion 1 of #158 never says what verify returns when no account is found."


def gap_verdict(base_verdict, *gaps):
    return dict(base_verdict, findings=list(gaps), gaps=list(gaps))


class EdgeRoutingTests(DependencyItemCase):
    def test_an_edge_gap_alone_sends_no_analyst_turn_and_spends_no_round(self):
        self.step(self.verdict, recorded=lambda issue: {701})
        self.assertEqual(self.sent, [])
        self.assertFalse(self.row().get("dispatches"))
        self.assertEqual(self.row()["turns"], 1, "the turn recorded before this review is the only one")

    def test_with_a_writable_gap_the_analyst_turn_carries_only_the_writable_gap(self):
        self.verdict = gap_verdict(self.verdict, dict(issue=601, reason=REASON), dict(issue=158, reason=WRITABLE))
        self.step(self.verdict, recorded=lambda issue: {701})
        self.assertEqual(len(self.sent), 1)
        self.assertEqual([item["reason"] for item in self.sent[0]["packet"]["items"]], [WRITABLE])

    def test_the_architect_gets_the_edge_once_whatever_its_wording_and_it_holds_no_task(self):
        first = rc.architect_gaps({}, self.verdict)
        again = rc.architect_gaps({}, gap_verdict(self.verdict, dict(issue=601, reason=REASON.replace("uses nothing", "reads nothing of"))))
        self.assertEqual([g["reason"] for g in first], [g["reason"] for g in again])
        self.assertEqual(len(first), 1)
        self.assertIn((601, REASON), holds_nothing({}, 32, self.verdict))

    def test_a_live_edge_is_filed_once_for_the_architect_holds_nothing_and_is_quiet_when_reworded_or_repeated(self):
        self.recorded[601] = [701]
        self.assertTrue(self.drive_once()[-1]["ready"])
        self.assertEqual(len(self.store.state["incidentalFindings"]), 1)
        self.verdict = gap_verdict(self.verdict, dict(issue=601, reason=REASON.replace("uses nothing", "reads nothing of")))
        self.drive_once()
        self.assertEqual(len(self.store.state["incidentalFindings"]), 1)
        self.assertNotIn(601, self.row().get("faultIssues", []), "the edge releases nothing else the Task is held for")
        self.assertEqual(self.sent, [])

    def test_an_edge_that_is_gone_is_dropped_and_filed_for_nobody(self):
        self.recorded[601] = []
        self.drive_once()
        self.assertEqual(self.store.state.get("incidentalFindings", {}), {})


class SetBoundTests(base.CorrectionCase):
    def finding(self, issue, n):
        gap = dict(issue=issue, reason=f"Criterion {n} of #{issue} says nothing observable about the returned value.")
        return dict(base.verdict(), questionRoutes=[], findings=[gap], gaps=[gap])

    def spend(self, found, turns):
        for _ in range(turns):
            self.bodies[601] = base.TASK + f"\nNote {self.now}.\n"  # a new packet each turn, as the reviewer's findings change the text
            self.assertEqual(self.step(found), rc.CORRECTING)
            self.settle(None, disposition="interrupted")
            self.assertEqual(self.step(), rc.CORRECTING)
            self.now += 700

    def test_turns_spent_on_one_gap_set_do_not_starve_a_different_set_and_each_set_stops_at_the_bound(self):
        self.bodies[32] = base.NUMBERED
        with patch.object(planning_filing, "TASK_LIMIT", 3), patch.object(rc, "ROUNDS", 1):  # a turn launches at most three times for one Task
            self.spend(self.finding(601, 7), 1)
            self.assertEqual(self.step(self.finding(601, 7)), rc.OWNER)
            self.assertEqual(len(self.sent), 1)
            self.spend(self.finding(158, 2), 1)
            self.assertEqual(len(self.sent), 2, "the new set was sent its own turns")
            self.assertEqual(self.step(self.finding(158, 2)), rc.OWNER)
            self.assertEqual(len(self.sent), 2)

    def test_turns_recorded_before_gap_sets_were_named_belong_to_the_set_they_were_sent_for(self):
        self.bodies[32] = base.NUMBERED
        self.store.state["requirementCorrections"] = {"32": dict(status="failed", anchor=158, turns=6, turnsFor="the-old-stuck-set", at=self.now,
                                                                 dispatches=[self.now - 600 * n for n in range(1, 7)])}
        self.assertEqual(self.step(self.finding(601, 7)), rc.CORRECTING)
        self.settle(None, disposition="interrupted")
        self.step()
        self.bodies[601] = base.TASK + "\nNote.\n"
        self.now += 700
        self.assertEqual(self.step(self.finding(601, 7)), rc.CORRECTING, "the old turns did not move to the new set")
        self.assertEqual(len(self.sent), 2)


class MissingTaskReviewTests(unittest.TestCase):
    def setUp(self):
        self.ctx = dict(digest="a" * 64, feature=dict(number=1), requirement=dict(number=2, criteria=["Return the recorded value."]),
                        tasks=[dict(number=3, criteria=["Implement and test the result."])], questions=[],
                        size=dict(ready=True, proposedCount=1, otherIteration=[]), filing=dict(labels=["tooling"], milestone="MVP1"))
        self.report = dict(digest="a" * 64, outcomes=[dict(issue=i, results=["Return a value."]) for i in (2, 3)], questions=[],
                           criteria=[dict(criterion=1, expected="The value is returned.", implementation=[dict(task=3, criterion=1)],
                                          verification=[], existing=dict(implementation=[], verification=[]))],
                           gaps=[dict(issue=2, kind="missing-task", reason="No Task verifies criterion 1.")])

    def test_a_missing_task_gap_without_new_tasks_is_refused_with_the_reason_to_supply_them(self):
        with self.assertRaisesRegex(Refused, "newTasks"):
            evaluate(self.ctx, self.report, Mock())

    def test_a_missing_task_gap_with_its_new_task_is_accepted_and_queued_for_filing(self):
        self.report["newTasks"] = [dict(title="Verify the recorded value", covers=[dict(criterion=1, role="verification")],
                                        body="### Outcome\nVerify the recorded value.\n\n### Acceptance criteria\n"
                                             "- [ ] 1. Given a record, when read, then its stored value is returned.")]
        self.assertEqual(evaluate(self.ctx, self.report, Mock())["proposedTasks"], 1)


class CompleteTaskTests(base.CorrectionCase):
    def setUp(self):
        super().setUp()
        ctx = base.context()
        ctx["tasks"][0]["state"] = "closed"  # #157 is complete: merged and closed
        self.store.state["tasks"]["157"] = dict(stage="complete")
        self.store.state["landedTasks"] = {"157": dict(status="merged")}
        self.store.state["actions"][base.REVIEW]["evidence"] = save_bytes(self.archive, canonical(dict(context=ctx, head=base.REVISION)))
        self.bodies[157] = base.TASK
        self.bodies[32] = base.NUMBERED
        gap = dict(issue=157, reason="Criterion 1 of #157 does not say what verify returns when no account is found.")
        self.found = dict(requirement=32, ready=False, next="correct-requirement", receipt=base.REVIEW, delivers={}, questionRoutes=[],
                          findings=[gap], gaps=[gap])

    def read(self, args):
        row = super().read(args)
        if args[1].endswith("/157"):
            row["state"] = "closed"
        return row

    def test_a_gap_on_the_text_of_a_complete_task_is_the_analysts_and_its_corrected_description_is_written(self):
        self.assertEqual(self.step(self.found), rc.CORRECTING)
        self.assertEqual([task["number"] for task in self.sent[0]["packet"]["tasks"]], [157])
        self.settle(dict(requirement=32, bodies=[dict(issue=157, body=base.TASK_CORRECTED)]))
        self.assertEqual(self.step(), rc.REVIEWING)
        self.assertEqual((self.writes, self.bodies[157]), ([157], base.TASK_CORRECTED))
        self.assertEqual(self.store.state["tasks"]["157"], dict(stage="complete"), "its delivery state is untouched")


class NextStepTests(base.CorrectionCase):
    def test_the_fault_names_who_holds_the_next_step_for_each_open_gap(self):
        self.bodies[32] = base.NUMBERED
        edge = dict(issue=601, reason=REASON)
        missing = dict(issue=32, kind="missing-task", reason="No Task verifies criterion 1.")
        writable = dict(issue=158, reason=WRITABLE)
        verdict = dict(base.verdict(), questionRoutes=[], findings=[edge, missing, writable], gaps=[edge, missing, writable])
        with patch.object(rc, "ROUNDS", 1):
            self.step(verdict, recorded=lambda issue: {701})
            self.settle(None, disposition="interrupted")
            self.step()
            self.step(verdict, recorded=lambda issue: {701})
        said = self.out.getvalue()
        self.assertRegex(said, r"business analyst[^\n]*#158")
        self.assertRegex(said, r"architect[^\n]*#601 -> #701")
        self.assertRegex(said, r"reviewer[^\n]*newTasks")

    def test_the_stalled_line_reader_words_each_holder_from_the_verdict(self):
        verdict = dict(gaps=[dict(issue=601, reason=REASON), dict(issue=32, kind="missing-task", reason="No Task verifies criterion 1."),
                             dict(issue=158, reason=WRITABLE)])
        said = rc.next_steps(verdict)
        self.assertIn("architect", said)
        self.assertIn("newTasks", said)
        self.assertEqual(rc.next_steps(dict(verdict, proposedTasks=1)).count("newTasks"), 0, "the Tasks are already proposed")


if __name__ == "__main__":
    unittest.main()
