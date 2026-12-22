"""A Requirement's review and correction end, and hold only the Tasks an open gap touches (live #479, #134 and #131)."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import hashlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import test_requirement_correction as base
from kit.runtime import analyst, planning_filing, requirement_correction as rc, requirement_drive as drive
from kit.runtime.admission import LaunchHeld
from kit.runtime.authority import canonical
from kit.runtime.plans import save_bytes
from test_effects import MemoryStore

BINDING = dict(slug="o/r", root=".", project=dict(tracker=dict(requirementCoverage=True)))
NOW = 1_000_000


def digest(criteria):
    return hashlib.sha256(canonical(criteria)).hexdigest()


class StandingCase(unittest.TestCase):
    """Requirement #2 as its last settled review found it: criterion 2 has no owning Task (the live #479 and #134 gap, which
    no description supplies), and Task #4 has a wording gap of its own. A newer review of it is out."""

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.cfg = dict(machine="m", witness=scratch.name + "/head")
        self.archive = Path(self.cfg["witness"]).with_suffix(".requirement-evidence")
        self.tasks = {3: ["Return the value."], 4: ["Say it."], 5: ["Keep it."]}
        self.context = dict(digest="a" * 64, feature=dict(number=1), questions=[],
                            requirement=dict(number=2, criteria=["Return the recorded value.", "Archive an expired record."]),
                            tasks=[dict(number=n, state="open", criteria=c) for n, c in self.tasks.items()],
                            size=dict(ready=True, proposedCount=3, otherIteration=[]))
        none = dict(existing=dict(implementation=[], verification=[]))
        self.report = dict(digest="a" * 64, questions=[],
                           outcomes=[dict(issue=n, results=["One."]) for n in (2, 3, 4, 5)],
                           criteria=[dict(criterion=1, expected="Returned.", implementation=[dict(task=3, criterion=1)],
                                          verification=[dict(task=3, criterion=1)], **none),
                                     dict(criterion=2, expected="Archived.", implementation=[], verification=[], **none)],
                           gaps=[dict(issue=4, reason="Criterion 1 has no observable result.")])
        self.store = MemoryStore()
        evidence = save_bytes(self.archive, canonical(dict(context=self.context, head="h")))
        assessment = save_bytes(self.archive, canonical(self.report))
        self.store.state.update(
            project="o/r", owner=dict(machine="m"), stages={"2/requirement-review": ["a1", "a2"]},
            actions=dict(a1=dict(id="a1", issue=2, status="settled", disposition="approved", evidence=evidence, assessment=assessment),
                         a2=dict(id="a2", issue=2, status="reserved", reservedAt=NOW - 7200)))

    def free(self, issue, criteria=None):
        return rc.unheld(self.cfg, self.store.state, 2, issue, digest(criteria or self.tasks[issue]))


class UnheldTests(StandingCase):
    def test_a_task_no_open_gap_names_starts_while_a_newer_review_is_out_and_the_task_a_gap_names_waits(self):
        self.assertEqual([self.free(3), self.free(4), self.free(5)], [True, False, True])

    def test_a_task_whose_criteria_changed_or_that_the_correction_may_rewrite_or_with_no_verdict_before_waits(self):
        self.assertFalse(self.free(3, ["Return something else."]))
        evidence = save_bytes(self.archive, canonical(dict(tasks=[dict(number=5)])))
        self.store.state.update(requirementCorrections={"2": dict(status="dispatched", action="c1")})
        self.store.state["actions"]["c1"] = dict(id="c1", status="reserved", evidence=evidence)
        self.assertEqual([self.free(3), self.free(5)], [True, False])
        self.store.state["actions"]["a1"].update(status="reserved")
        self.assertFalse(self.free(3))

    def test_a_verdict_that_cannot_be_read_again_holds_the_task(self):
        self.store.state["actions"]["a1"]["assessment"] = "0" * 64
        self.assertFalse(self.free(3))


class TaskReviewTests(StandingCase):
    def review(self, issue):
        out = dict(requirement=2, ready=False, next="await-requirement-review", receipt="a2",
                   taskCriteria={str(n): digest(c) for n, c in self.tasks.items()})
        return analyst.require_task_review(self.cfg, self.store, BINDING, issue, lambda: True, None,
                                           ready=Mock(return_value=dict(ready=True, size=dict(requirement=2), gaps=[])),
                                           review=Mock(return_value=out), observe=Mock(return_value=dict(tasks=[])))

    def test_live_131_and_479_a_review_of_the_corrected_text_out_holds_only_the_tasks_the_last_verdict_holds(self):
        self.assertEqual(self.review(3)["ready"], True)
        self.assertEqual(self.review(5)["ready"], True)
        with self.assertRaisesRegex(LaunchHeld, "Task #4 under Requirement #2 requires await-requirement-review"):
            self.review(4)

    def test_a_first_review_with_no_verdict_before_it_holds_every_task(self):
        self.store.state["actions"]["a1"].update(status="reserved")
        with self.assertRaisesRegex(LaunchHeld, "requires await-requirement-review"):
            self.review(3)


class StalledTests(StandingCase):
    def setUp(self):
        super().setUp()
        self.store.state["requirementCorrections"] = {
            "2": dict(status="written", anchor=3, at=NOW - 3000, dispatches=[NOW - 7200, NOW - 3000],
                      items="#2 Criterion 2 has no owning Task")}

    def test_a_requirement_out_past_its_bound_with_tasks_waiting_is_one_line_naming_the_gap_the_tasks_and_the_step(self):
        (said, line), = drive.stalled(self.cfg, self.store.state, NOW)
        self.assertEqual(said[2], (4,))
        for text in ("Requirement #2", "120 min", "1 Task(s) waiting (#4)", "Criterion 2 has no owning Task", "turn 2 of 5"):
            self.assertIn(text, line)

    def test_the_line_is_said_once_and_nothing_is_said_inside_the_bound_or_when_no_task_waits(self):
        out, memory = io.StringIO(), {}
        for _ in range(2):
            drive.drive(self.cfg, self.store, BINDING, lambda: True, None, memory=memory, review=lambda *a: None,
                        clock=lambda: NOW, out=out)
        self.assertEqual(out.getvalue().count("Requirement fault: Requirement #2"), 1)
        self.assertEqual(drive.stalled(self.cfg, self.store.state, NOW - 5000), [])
        self.store.state["requirementCorrections"]["2"]["dispatches"] = [NOW - 7200] * 5
        self.assertIn("correction stopped after 5 turns", drive.stalled(self.cfg, self.store.state, NOW)[0][1])
        self.store.state["actions"]["a1"]["assessment"] = save_bytes(self.archive, canonical(
            dict(self.report, gaps=[], criteria=[dict(c, implementation=[dict(task=3, criterion=1)], verification=[dict(task=3, criterion=1)])
                                                 for c in self.report["criteria"]])))
        self.assertEqual(drive.stalled(self.cfg, self.store.state, NOW), [])


class BoundedCorrectionTests(base.CorrectionCase):
    def test_live_134_a_reviewer_that_finds_a_new_gap_each_time_ends_after_the_turn_bound_in_a_day_with_the_conflict_named(self):
        self.bodies[32] = base.NUMBERED

        def finding(n):
            gap = dict(issue=32, reason=f"Criterion {n} has no owning Task; none is proposed because the Requirement already has ten Tasks.")
            return dict(base.verdict(), questionRoutes=[], findings=[gap], gaps=[gap])
        # three turns stand for the bound of five: the fixture's own launch budget is four
        with patch.object(planning_filing, "TASK_LIMIT", 3), patch.object(rc, "ROUNDS", 3), patch.object(rc, "CEILING", 1):
            for n in range(1, rc.ROUNDS + 1):
                self.bodies[601] = base.TASK + f"\nNote {n}.\n"
                self.assertEqual(self.step(finding(n)), rc.CORRECTING)
                self.settle(None, disposition="interrupted")
                self.assertEqual(self.step(), rc.CORRECTING)
            self.assertEqual(self.step(finding(9)), rc.OWNER)
            self.assertEqual(self.step(finding(9)), rc.OWNER)
            self.assertEqual((len(self.sent), self.asked), (3, []))
            said = self.out.getvalue()
            self.assertEqual(said.count("had 3 correction turns in the last day"), 1)
            self.assertNotIn("never split", said)  # a missing owner is filed under the coverage-gap exception, no longer unmeetable
            self.assertIn(32, self.store.state["requirementCorrections"]["32"]["faultIssues"])
            self.now += rc.DAY + 1
            self.assertEqual(self.step(finding(10)), rc.CORRECTING)
            self.assertEqual(len(self.sent), 4)


class UnfiledCoverageTests(unittest.TestCase):
    def test_live_479_a_requirement_past_the_limit_is_not_refused_for_its_unowned_criteria_gap_tasks(self):
        original = dict(repository="o/r", decisionOwner=None, feature=dict(number=1), requirement=dict(number=2), questions=[], filing={},
                        tasks=[dict(number=n) for n in range(13)], size=dict(iteration="i", otherIteration=[]))
        self.assertIsNone(planning_filing.batch_scope(original, dict(original), [], 0, placed=True))
        self.assertIsNone(planning_filing.batch_scope(original, dict(original), [], 1, placed=True))
        with self.assertRaisesRegex(planning_filing.Refused, "capacity"):
            planning_filing.batch_scope(original, dict(original), [], 1)


if __name__ == "__main__":
    unittest.main()
