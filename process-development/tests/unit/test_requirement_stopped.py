"""A Requirement whose correction stopped at its bound holds only the Tasks a gap names, and the architect owns the rest."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
from unittest.mock import Mock

from kit.runtime import analyst, requirement_drive as drive
from kit.runtime.admission import LaunchHeld
from test_requirement_hold_ends import BINDING, NOW, StandingCase, digest


def gap(*affected):
    """The live shape: a Requirement criterion's contradiction the owner's recorded answer decides, written into Task text."""
    return dict(issue=2, criterion=2, reason="Correct #%d criterion 1 to match #2 criterion 2: allow the header difference." % affected[-1],
                conflict="contradiction", resolution="owner-answer", requirementMatches=True, affected=[2, *affected])


class StoppedCase(StandingCase):
    def stop(self, turns):
        self.store.state["requirementCorrections"] = {"2": dict(
            status="written", anchor=3, at=NOW - 100, items="#2 header", dispatches=[NOW - 100 - n for n in range(turns)],
            dispatchActions=["t%d" % n for n in range(turns)])}

    def review(self, issue, *gaps):
        verdict = dict(requirement=2, ready=False, next="correct-requirement", receipt="r", findings=[], gaps=list(gaps),
                       delivers={"3": [1], "4": [1], "5": [2]}, taskCriteria={str(n): digest(c) for n, c in self.tasks.items()})
        return analyst.require_task_review(self.cfg, self.store, BINDING, issue, lambda: True, None, clock=lambda: NOW,
                                           ready=Mock(return_value=dict(ready=True, size=dict(requirement=2), gaps=[])),
                                           review=Mock(return_value=verdict), correct=Mock(return_value=None), file=lambda found: None)

    def findings(self):
        return [(i["issue"], i["status"], i["source"]) for i in self.store.state.get("incidentalFindings", {}).values()]


class StoppedCorrectionTests(StoppedCase):
    def test_a_stopped_correction_does_not_hold_a_task_for_a_gap_about_a_siblings_criterion(self):
        self.stop(5)
        self.assertTrue(self.review(5, gap(4))["ready"])

    def test_a_stopped_correction_holds_the_task_whose_own_criterion_a_gap_names_and_the_architect_is_owed_its_gap(self):
        self.stop(5)
        with self.assertRaisesRegex(LaunchHeld, "requires correct-requirement"):
            self.review(5, gap(5))
        self.assertEqual(self.findings(), [(5, "awaiting-architect", "requirement-correction/2")])
        tip = self.store.read()[0]
        with self.assertRaises(LaunchHeld):
            self.review(5, gap(5))
        self.assertEqual(self.store.read()[0], tip, "an idle pass writes nothing")

    def test_a_correction_inside_its_bound_holds_the_task_as_before_and_files_nothing(self):
        self.stop(4)
        with self.assertRaisesRegex(LaunchHeld, "requires correct-requirement"):
            self.review(5, gap(4))
        self.assertEqual(self.findings(), [])


class StoppedLineTests(StoppedCase):
    def test_the_fault_line_of_a_stopped_correction_names_who_holds_the_next_step(self):
        self.stop(5)
        self.store.state["requirementCorrections"]["2"]["dispatches"] = [NOW - 7200] * 5
        (_, line), = drive.stalled(self.cfg, self.store.state, NOW)
        self.assertIn("correction stopped after 5 turns", line)
        self.assertIn("the architect holds the next step", line)
