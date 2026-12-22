"""A Requirement's correction is carried by the Requirement, not by the readiness of the Task that anchors it."""
import io
import unittest

from kit.runtime import requirement_drive as drive
from test_effects import MemoryStore

BINDING = dict(project=dict(tracker=dict(requirementCoverage=True)))


class CarryTests(unittest.TestCase):
    def test_the_requirement_is_reviewed_and_its_verdict_worked_whatever_the_anchor_task_waits_for(self):
        calls = []
        verdict = dict(ready=False, next="correct-requirement", receipt="r")
        result = drive.carry({}, None, BINDING, 131, 770, True, None,
                             assess=lambda *a, **k: calls.append(("assess", a[3], k)) or dict(verdict),
                             advance=lambda *a, **k: calls.append(("advance", a[3], a[5].get("next") if len(a) > 5 else None)))
        self.assertEqual(calls, [("advance", 131, None), ("assess", 131, dict(behalf=770)), ("advance", 131, "correct-requirement")])
        self.assertEqual(result["issue"], 770)

    def test_a_verdict_that_asks_no_correction_is_not_advanced_again(self):
        calls = []
        drive.carry({}, None, BINDING, 131, 770, True, None, assess=lambda *a, **k: dict(ready=True, next="ready"),
                    advance=lambda *a, **k: calls.append(a))
        self.assertEqual(len(calls), 1)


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

    def test_an_anchor_that_reached_its_requirement_is_not_carried_twice(self):
        reached = lambda *a: dict(issue=770, requirement=131, ready=False, next="await-requirement-review")
        drive.drive({}, self.store, BINDING, lambda: True, None, memory={}, review=reached, clock=lambda: 1000,
                    step=lambda *a: self.fail("carried twice"))
