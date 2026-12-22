"""A Requirement's correction is carried by the Requirement, not by the readiness of the Task that anchors it."""
import io
import unittest

from kit.runtime import requirement_drive as drive
from test_effects import MemoryStore

BINDING = dict(project=dict(tracker=dict(requirementCoverage=True)))


class CarryTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore()
        self.store.state["requirementCorrections"] = {"131": dict(status="written", anchor=770, turns=2)}
        self.calls = []

    def run_carry(self, verdict, moved):
        out = io.StringIO()
        def advance(*a, **k):
            self.calls.append(("advance", len(a) > 5))
            return moved if len(a) > 5 else None
        result = drive.carry({}, self.store, BINDING, 131, 770, True, None, assess=lambda *a, **k: dict(verdict), advance=advance,
                             release=lambda *a: self.calls.append(("release", a[4], len(a[7]))),
                             file=lambda *a: self.calls.append(("file", a[4], len(a[6]["gaps"]))), update=lambda cfg, store, binding, enabled, requirement, change: change(store.state["requirementCorrections"][str(requirement)]), out=out)
        return result, out.getvalue()

    def test_a_verdict_the_analyst_carries_is_left_to_it(self):
        verdict = dict(ready=False, next="correct-requirement", receipt="r", gaps=[])
        result, said = self.run_carry(verdict, "await-requirement-correction")
        self.assertEqual((self.calls, result["issue"], said), ([("advance", False), ("advance", True)], 770, ""))

    def test_a_verdict_that_asks_no_correction_is_not_advanced_again(self):
        result, _ = self.run_carry(dict(ready=True, next="ready"), None)
        self.assertEqual(self.calls, [("advance", False)])

    def test_a_verdict_with_nothing_for_the_analyst_is_released_filed_and_ended_so_no_task_waits_on_no_one(self):
        """Live #131: its review finds a duplicate owner and a product contradiction, no gap the analyst may write."""
        verdict = dict(ready=False, next="correct-requirement", receipt="r", gaps=[
            dict(issue=341, reason="dup", conflict="duplicate-owner", affected=[341, 923]),
            dict(issue=863, reason="same", conflict="contradiction", affected=[131, 863])])
        _, said = self.run_carry(verdict, None)
        self.assertEqual(self.calls, [("advance", False), ("advance", True), ("release", 131, 1), ("file", 131, 1)])
        self.assertEqual(self.store.state["requirementCorrections"]["131"]["status"], "closed")
        self.assertIn("Requirement #131 correction ended", said)


class StalledAnchorTests(unittest.TestCase):
    """Live shape: #131 `written`, its anchor #770 blocked by #769, so the anchor's own readiness answers before its Requirement."""
    def setUp(self):
        self.store = MemoryStore()
        self.store.state["requirementCorrections"] = {"131": dict(status="written", anchor=770, turns=2)}

    def test_an_anchor_held_on_its_own_readiness_hands_its_requirement_to_the_requirement_step(self):
        steps = []
        held = lambda *a: dict(issue=770, ready=False, next="correct-task-readiness", gaps=[])
        done = drive.drive({}, self.store, BINDING, lambda: True, None, memory={}, review=held, clock=lambda: 1000,
                           step=lambda cfg, store, binding, requirement, anchor, enabled, capacity: steps.append((requirement, anchor)))
        self.assertEqual((steps, done), ([(131, 770)], [131]))

    def test_an_anchor_that_reached_its_requirement_is_carried_too_because_task_review_always_names_the_requirement(self):
        """The shape task_review really returns (assess/evaluate set `requirement`): carry was dead code behind `requirement is None`."""
        steps = []
        reached = lambda *a: dict(issue=770, requirement=131, ready=False, next="correct-requirement", receipt="r", gaps=[])
        done = drive.drive({}, self.store, BINDING, lambda: True, None, memory={}, review=reached, clock=lambda: 1000,
                           step=lambda cfg, store, binding, requirement, anchor, enabled, capacity: steps.append((requirement, anchor)))
        self.assertEqual((steps, done), ([(131, 770)], [131]))

    def test_the_live_131_shape_a_review_that_asks_a_correction_nobody_can_write_ends_the_correction_through_drive(self):
        verdict = dict(ready=False, next="correct-requirement", receipt="r", requirement=131, gaps=[
            dict(issue=341, reason="dup", conflict="duplicate-owner", affected=[341, 923]),
            dict(issue=863, reason="same", conflict="contradiction", affected=[131, 863])])
        calls = []
        def step(cfg, store, binding, requirement, anchor, enabled, capacity):
            return drive.carry(cfg, store, binding, requirement, anchor, enabled, capacity, assess=lambda *a, **k: dict(verdict),
                               advance=lambda *a, **k: None, release=lambda *a: calls.append(("release", a[4])),
                               file=lambda *a: calls.append(("file", a[4])),
                               update=lambda cfg, store, binding, enabled, req, change: change(store.state["requirementCorrections"][str(req)]),
                               out=io.StringIO())
        drive.drive({}, self.store, BINDING, lambda: True, None, memory={},
                    review=lambda *a: dict(verdict, issue=770), clock=lambda: 1000, step=step)
        self.assertEqual(calls, [("release", 131), ("file", 131)])
        self.assertEqual(self.store.state["requirementCorrections"]["131"]["status"], "closed")


class UnrowedTests(unittest.TestCase):
    def test_a_settled_review_that_asks_a_correction_with_no_row_is_driven_once_per_receipt(self):
        from unittest import mock
        state = dict(stages={"140/requirement-review": ["rcpt"], "141/requirement-review": ["x"]}, requirementCorrections={})
        verdict = dict(ready=False, next="correct-requirement")
        context = dict(tasks=[dict(number=7, state="open", criteria=["c"])])
        memory = {}
        with mock.patch("kit.runtime.requirement_correction.standing", lambda cfg, st, n: (context, verdict) if n == 140 else None), \
                mock.patch("kit.runtime.requirement_correction.unstarted_tasks", lambda st, ctx: [7]), \
                mock.patch("kit.runtime.requirement_correction.unheld", lambda *a: False):
            self.assertEqual(drive.unrowed({}, state, memory), [(140, 7)])
            self.assertEqual(drive.unrowed({}, state, memory), [(140, 7)], "a row not yet started is offered again, not marked read")
            state["requirementCorrections"]["140"] = dict(status="closed")
            memory.clear()
            self.assertEqual(drive.unrowed({}, state, memory), [], "a closed correction is the end of one")
