"""A Requirement's review gaps go to the step that can carry them out: a dependency-edge gap to the architect (never the analyst, never
counted against its turns), the daily bound counts one gap set at a time, a missing Task is filed from the reviewer's newTasks, and the
text of a complete Task (never rewritten) is filed once for the architect."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import io
import unittest
from unittest.mock import Mock, patch

from kit.runtime import analyst, requirement_correction as rc
from kit.runtime.authority import canonical
from kit.runtime.correction_release import holds_nothing
from kit.runtime.dispatch import Refused
from kit.runtime.plans import save_bytes
from kit.runtime.requirement_review import evaluate
import test_requirement_correction as base
from test_requirement_dependency_items import BINDING, DependencyItemCase, REASON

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

    def test_an_edge_already_filed_is_never_read_again_and_one_that_cannot_be_read_is_filed_on_a_later_pass(self):
        reads, fail = [], [True]
        def report(binding, issue, read=None):
            reads.append(issue)
            if fail[0]:
                raise Refused("tracker unavailable")
            return self.report(binding, issue)
        self.recorded[601] = [701]
        edges = rc.edge_gaps(self.verdict)
        with patch("kit.runtime.blockers.blocker_report", report):
            analyst._file_edges(self.cfg, self.store, BINDING, lambda: True, 32, edges)
            self.assertEqual(self.store.state.get("incidentalFindings", {}), {}, "a failed read files nothing")
            fail[0] = False
            analyst._file_edges(self.cfg, self.store, BINDING, lambda: True, 32, edges)
            analyst._file_edges(self.cfg, self.store, BINDING, lambda: True, 32, edges)
        self.assertEqual(len(self.store.state["incidentalFindings"]), 1)
        self.assertEqual(reads, [601, 601], "the pass after it was filed read nothing")

    def test_in_the_mixed_fault_path_an_edge_is_filed_only_through_the_edge_route(self):
        writable = dict(issue=158, reason=WRITABLE)
        self.verdict = gap_verdict(self.verdict, dict(issue=601, reason=REASON), writable)
        key = rc.items_key([writable])
        self.store.state["requirementCorrections"] = {"32": dict(
            status="failed", anchor=158, turns=5, turnsFor=key, at=self.now - 4000, dispatches=[self.now - 5000 * n for n in range(1, 6)],
            dispatchActions=[f"t{n}" for n in range(5)], turnKeys={f"t{n}": key for n in range(5)})}
        self.step(self.verdict, recorded=lambda issue: {701})
        self.assertEqual(self.row()["faultIssues"], [158], "the edge's Task is not released into the bulk finding")
        self.assertEqual(len(self.store.state["incidentalFindings"]), 1)


class SeededCase(base.CorrectionCase):
    """A Requirement whose row already records turns of named gap sets (the records the process itself writes at a dispatch), so that
    the real bound can be reached without launching five sessions."""

    def finding(self, issue, n):
        gap = dict(issue=issue, reason=f"Criterion {n} of #{issue} says nothing observable about the returned value.")
        return dict(base.verdict(), questionRoutes=[], findings=[gap], gaps=[gap])

    def key(self, issue, n):
        return rc.items_key([dict(issue=issue, reason=self.finding(issue, n)["gaps"][0]["reason"])])

    def seed(self, *sets):
        """sets: (issue, criterion, turns) in the order they were sent, spread over the last hours of the day."""
        dispatches, actions, keys, count = [], [], {}, 0
        for issue, n, turns in sets:
            for _ in range(turns):
                count += 1
                dispatches.append(self.now - 80000 + count * 5000)
                actions.append(f"t{count}")
                keys[f"t{count}"] = self.key(issue, n)
        issue, n, _ = sets[-1]
        self.bodies[32] = base.NUMBERED
        self.store.state["requirementCorrections"] = {"32": dict(
            status="failed", anchor=158, turns=sets[-1][2], turnsFor=self.key(issue, n), at=self.now - 4000, dispatches=dispatches,
            dispatchActions=actions, turnKeys=keys)}


class SetBoundTests(SeededCase):
    def test_five_turns_on_one_set_stop_that_set_at_the_real_bound_and_the_fifth_is_still_sent(self):
        self.seed((601, 7, 4))
        self.assertEqual(self.step(self.finding(601, 7)), rc.CORRECTING)
        self.settle(None, disposition="interrupted")
        self.step()
        self.now += 700
        self.bodies[601] = base.TASK + "\nNote.\n"
        self.assertEqual(self.step(self.finding(601, 7)), rc.OWNER)
        self.assertEqual(len(self.sent), 1)

    def test_four_turns_on_one_set_do_not_starve_a_different_set_that_has_had_one(self):
        self.seed((601, 7, 4), (158, 2, 1))
        self.assertEqual(self.step(self.finding(158, 2)), rc.CORRECTING)
        self.assertEqual(len(self.sent), 1)

    def test_a_set_that_used_its_five_turns_does_not_starve_a_different_set(self):
        self.seed((601, 7, 5))
        self.assertEqual(self.step(self.finding(158, 2)), rc.CORRECTING)
        self.assertEqual(len(self.sent), 1)

    def test_five_turns_on_the_same_set_stop_it_as_before_and_send_nothing(self):
        self.seed((601, 7, 5))
        self.assertEqual(self.step(self.finding(601, 7)), rc.OWNER)
        self.assertEqual(self.sent, [])

    def test_turns_recorded_before_gap_sets_were_named_belong_to_the_set_they_were_sent_for(self):
        self.bodies[32] = base.NUMBERED
        self.store.state["requirementCorrections"] = {"32": dict(status="failed", anchor=158, turns=6, turnsFor="the-old-stuck-set", at=self.now,
                                                                 dispatches=[self.now - 600 * n for n in range(1, 7)])}
        self.assertEqual(self.step(self.finding(601, 7)), rc.CORRECTING)
        self.assertEqual(len(self.sent), 1)


class CeilingTests(SeededCase):
    def test_sets_of_five_turns_each_cannot_run_without_end_the_daily_ceiling_stops_the_fourth_set_and_names_itself(self):
        self.seed((601, 1, 5), (601, 2, 5), (601, 3, 4))
        self.assertEqual(self.step(self.finding(158, 4)), rc.CORRECTING, "fourteen turns: still under the ceiling of fifteen")
        self.settle(None, disposition="interrupted")
        self.step()
        self.now += 700
        self.bodies[601] = base.TASK + "\nNote.\n"
        self.assertEqual(self.step(self.finding(158, 5)), rc.OWNER)
        self.assertIn("daily ceiling of 15", self.out.getvalue())
        self.assertEqual(len(self.sent), 1)


LEDGER = '\n<!-- criteria-ledger {"1":{"by":"qa-analyst","evidence":"x","hash":"abc"}} -->'


class CompleteTaskTests(base.CorrectionCase):
    def setUp(self):
        super().setUp()
        self.store.state["tasks"]["157"] = dict(stage="complete")
        self.store.state["landedTasks"] = {"157": dict(status="merged")}
        self.bodies[157] = base.TASK + LEDGER
        self.bodies[32] = base.NUMBERED
        self.complete = dict(issue=157, reason="Criterion 2 of #157 does not say what verify returns when no account is found.")
        self.writable = dict(issue=158, reason=WRITABLE)

    def verdict(self, *gaps):
        return dict(requirement=32, ready=False, next="correct-requirement", receipt=base.REVIEW, delivers={}, questionRoutes=[],
                    findings=list(gaps), gaps=list(gaps))

    def test_a_gap_on_a_complete_task_with_a_ledger_beside_one_on_an_unstarted_task_sends_the_unstarted_task_only(self):
        self.assertEqual(self.step(self.verdict(self.complete, self.writable)), rc.CORRECTING)
        self.assertEqual([[t["number"] for t in row["packet"]["tasks"]] for row in self.sent], [[158]])

    def test_a_gap_on_a_complete_task_alone_sends_no_turn_counts_no_round_and_raises_nothing(self):
        self.assertIsNone(self.step(self.verdict(self.complete)))
        self.assertEqual(self.sent, [])
        self.assertFalse(((self.store.state.get("requirementCorrections") or {}).get("32") or {}).get("dispatches"))

    def test_the_gap_is_filed_once_for_the_architect_whatever_its_wording_and_holds_no_task(self):
        verdict = self.verdict(self.complete)
        self.assertEqual(len(rc.text_gaps(self.store.state, verdict)), 1)
        reworded = self.verdict(dict(self.complete, reason="Criterion 2 of #157 should state what verify returns for an unknown account."))
        for found in (verdict, verdict, reworded):
            analyst._file_texts(self.cfg, self.store, self.binding, lambda: True, 32, rc.text_gaps(self.store.state, found))
        self.assertEqual(len(self.store.state["incidentalFindings"]), 1)
        self.assertEqual(holds_nothing(self.store.state, 32, verdict), {(157, self.complete["reason"])})

    def test_a_gap_about_one_tasks_text_holds_that_task_and_never_its_sibling(self):
        gap = dict(issue=32, criterion=6, conflict="contradiction", resolution="task-text", affected=[32, 157],
                   reason="Correct Task #157 criterion 2 to match the Requirement's criteria 6 and 7.")
        result = dict(requirement=32, ready=False, next="correct-requirement", delivers={"158": [6]}, findings=[], gaps=[gap])
        tasks = {"157": 1, "158": 1}
        self.assertTrue(rc.blocking(result, 158, tasks)["ready"], "the sibling that delivers criterion 6 builds to it and is not held")
        self.assertFalse(rc.blocking(result, 157, tasks)["ready"])
        own = dict(gap, resolution=None, affected=[32])
        own.pop("resolution")
        self.assertFalse(rc.blocking(dict(result, gaps=[own]), 158, tasks)["ready"], "the Requirement's own contradiction still holds its deliverers")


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
