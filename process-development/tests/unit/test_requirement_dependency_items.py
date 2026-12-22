"""A review item about recorded dependency edges is never the business analyst's to correct.

Live shape: a Requirement's criteria review found "Native dependencies on #A and #B are recorded though the Task says 'Blocked by:
none'". Only descriptions can be returned by the analyst, so every turn it was sent ended refused and was sent again for ever.
The edges are the project manager's: an item whose edges are no longer recorded is moot and holds nothing; an item whose edges
are still recorded stays a standing gap that the kit's own unsupported-dependency path (question_hold.disputed_by, then
release_disputed) ends, and in neither case is a turn dispatched to the analyst."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import io
import unittest
from unittest.mock import Mock, patch

from kit.runtime import analyst, question_hold, requirement_correction as rc, requirement_drive as drive
from test_requirement_correction import CorrectionCase, REVIEW

REASON = "Native dependencies on #701 and #702 are recorded though the Task says 'Blocked by: none' and the owner ruled they are not needed."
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


class LiveEdgeTests(DependencyItemCase):
    def test_an_item_about_edges_still_recorded_goes_to_the_unsupported_dependency_path_and_dispatches_no_analyst(self):
        self.recorded[601] = [701, 702]
        results = self.drive_once()
        self.assertEqual(self.sent, [], "no analyst turn is dispatched for an item that is about dependency edges")
        self.assertEqual(self.row()["routedEdges"], [[601, 701], [601, 702]])
        self.assertEqual(self.row()["status"], "written")
        # the words the Task stays held with (analyst.py composes them as "#<issue> <reason>") are the ones the kit's own path reads to end exactly those edges
        self.assertEqual(question_hold.disputed_by(f"#601 {REASON}", 601, [701, 702], [701, 702]), {701, 702})
        self.assertFalse(results[-1]["ready"], "the Task stays held until the kit's path ends the edges")
        self.assertIn("goes to the unsupported-dependency path", self.out.getvalue())


if __name__ == "__main__":
    unittest.main()
