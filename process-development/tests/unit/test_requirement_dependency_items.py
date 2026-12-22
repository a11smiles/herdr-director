"""A review item that is structurally about dependency edges (the kit's own `unsupported dependency #T -> #B:` finding) whose edge is
no longer recorded is moot; every other item, including one that mentions a dependency, goes to the analyst as it always did.

Live shape: a Requirement's criteria review found an unsupported edge that the project manager had already removed. Only descriptions
can be returned by the analyst, so every turn it was sent ended refused and was sent again for ever. Nothing is routed anywhere else:
an item whose edge is still recorded is sent to the analyst exactly as before, and a text that merely says "blocked by" is never taken
for a dependency item."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import io
import unittest
from unittest.mock import Mock, patch

from kit.runtime import analyst, requirement_correction as rc, requirement_drive as drive
from test_requirement_correction import CorrectionCase, NUMBERED, REVIEW

REASON = "unsupported dependency #601 -> #701: the Task's criterion uses nothing #701 delivers."
BINDING = dict(slug="o/r", root=".", project=dict(tracker=dict(requirementCoverage=True)))


def edge(number):
    return dict(repository="o/r", number=number, state="open", type="Task", rule="same-parent-peer")


class DependencyItemCase(CorrectionCase):
    def setUp(self):
        super().setUp()
        self.recorded = {601: []}
        self.verdict = dict(requirement=32, ready=False, next="correct-requirement", receipt=REVIEW, delivers={}, questionRoutes=[],
                            taskCriteria={"158": "d", "601": "d"}, findings=[dict(issue=601, reason=REASON)],
                            gaps=[dict(issue=601, reason=REASON)])
        self.store.state["requirementCorrections"] = {"32": dict(status="failed", anchor=601, turns=1)}
        self.memory = {}

    def report(self, binding, issue, read=None):
        return dict(repository="o/r", issue=issue, relationships=[edge(n) for n in self.recorded[issue]])

    def drive_once(self):
        """The backlog service's own entry point; the Task's review and the Requirement's step are the real ones, and only the
        tracker, the measured readiness and the review's verdict are stubs."""
        ready = Mock(return_value=dict(ready=True, size=dict(requirement=32), gaps=[]))
        results = []
        def review(cfg, store, binding, issue, enabled, capacity):
            results.append(analyst.task_review(cfg, store, binding, issue, enabled, capacity, ready=ready, review=lambda *a: dict(self.verdict),
                                               correct=lambda found=None: self.step(found), file=lambda found: None))
            return results[-1]
        step = lambda cfg, store, binding, requirement, anchor, enabled, capacity: drive.carry(
            cfg, store, binding, requirement, anchor, enabled, capacity, assess=lambda *a, **k: dict(self.verdict),
            advance=lambda cfg, store, binding, requirement, enabled, result=None: self.step(result), out=io.StringIO())
        with patch("kit.runtime.blockers.blocker_report", self.report), patch("kit.runtime.analyst.warm_board", create=True), \
                patch("kit.runtime.iteration_fit.warm_board", lambda *a: None):
            drive.drive(self.cfg, self.store, BINDING, lambda: True, None, memory=self.memory, review=review, step=step,
                        clock=lambda: self.now, out=io.StringIO())
            self.now += drive.EVERY
        return results

    def row(self):
        return self.store.state["requirementCorrections"]["32"]


class MootEdgeTests(DependencyItemCase):
    def test_an_item_about_edges_no_longer_recorded_is_dropped_dispatches_no_analyst_and_returns_the_requirement_to_review(self):
        self.recorded[601] = []
        results = self.drive_once()
        self.assertEqual(self.sent, [], "no analyst turn is dispatched for an item that is about dependency edges")
        self.assertEqual((self.row()["status"], self.row()["review"]), ("written", REVIEW), "the Requirement is back at review")
        self.assertEqual(self.row()["reviewAfresh"], REVIEW, "a fresh criteria review is due")
        self.assertTrue(results and results[-1]["ready"], "the Task the moot item held is no longer held by this correction")

    def test_a_moot_item_is_recorded_once_and_a_later_pass_writes_nothing(self):
        self.drive_once()
        tip = self.store.read()[0]
        self.drive_once()
        self.assertEqual(self.store.read()[0], tip)
        self.assertEqual(self.sent, [])


class NotDependencyTests(DependencyItemCase):
    def sent_to_analyst(self, reason, recorded=()):
        self.verdict["gaps"] = self.verdict["findings"] = [dict(issue=601, reason=reason)]
        self.assertEqual(self.step(self.verdict, recorded=lambda issue: set(recorded)), rc.CORRECTING)
        self.assertEqual(len(self.sent), 1, "the item goes to the analyst")
        self.assertNotIn("mootItems", self.row())

    def test_a_text_mixing_a_description_gap_with_a_blocked_by_clause_goes_to_the_analyst(self):
        self.sent_to_analyst("Criterion 2 never says what verify returns; the Task is also blocked by #701, which delivers nothing it uses.")

    def test_a_text_saying_a_screen_is_blocked_by_a_modal_goes_to_the_analyst(self):
        self.sent_to_analyst("The screen is blocked by a modal, so criterion 1 cannot be observed.")

    def test_the_untyped_native_dependencies_wording_goes_to_the_analyst(self):
        self.sent_to_analyst("Native dependencies on #701 and #702 are recorded though the Task says 'Blocked by: none'.")

    def test_a_typed_dependency_finding_that_also_states_a_description_gap_goes_to_the_analyst(self):
        self.sent_to_analyst(REASON + " Criterion 3 is also missing a measure.")


class LiveEdgeTests(DependencyItemCase):
    def test_an_item_whose_edge_is_still_recorded_goes_to_the_analyst_as_it_always_did(self):
        self.verdict["gaps"] = self.verdict["findings"] = [dict(issue=601, reason=REASON)]
        self.assertEqual(self.step(self.verdict, recorded=lambda issue: {701}), rc.CORRECTING)
        self.assertEqual(len(self.sent), 1)
        self.assertNotIn("routedEdges", self.row())
        self.assertNotIn("goes to the unsupported-dependency path", self.out.getvalue())


class ReadTests(DependencyItemCase):
    def test_the_tracker_is_read_once_for_a_task_however_many_items_name_it(self):
        reads = []
        def recorded(issue):
            reads.append(issue)
            return set()
        self.verdict["gaps"] = self.verdict["findings"] = [dict(issue=601, reason=REASON),
                                                          dict(issue=601, reason=REASON.replace("#701", "#702"))]
        self.step(self.verdict, recorded=recorded)
        self.assertEqual(reads, [601])

    def test_a_failed_read_keeps_the_item_for_the_analyst(self):
        def recorded(issue):
            raise rc.Refused("tracker unavailable")
        self.verdict["gaps"] = self.verdict["findings"] = [dict(issue=601, reason=REASON)]
        self.assertEqual(self.step(self.verdict, recorded=recorded), rc.CORRECTING)
        self.assertEqual(len(self.sent), 1)


class RepeatedFindingTests(DependencyItemCase):
    def test_a_fresh_review_that_repeats_the_moot_finding_is_released_not_awaited_for_ever(self):
        self.bodies[32] = NUMBERED
        self.assertEqual(self.step(self.verdict, recorded=lambda issue: set()), rc.REVIEWING)
        again = "e" * 64
        self.store.state["actions"][again] = dict(self.store.state["actions"][REVIEW], id=again, ordinal=2)
        self.store.state["stages"]["32/requirement-review"] = [REVIEW, again]
        repeated = dict(self.verdict, receipt=again)
        self.assertEqual(self.step(repeated, recorded=lambda issue: set()), rc.OWNER)
        self.assertIn(601, self.row()["faultIssues"], "the Task the finding named no longer holds")
        self.assertEqual(len(self.store.state["incidentalFindings"]), 1)
        self.assertEqual(self.sent, [])
        self.assertEqual(self.step(repeated, recorded=lambda issue: set()), rc.OWNER)
        self.assertEqual(len(self.store.state["incidentalFindings"]), 1, "released once, and quiet after")


if __name__ == "__main__":
    unittest.main()
