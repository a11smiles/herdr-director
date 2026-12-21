"""A correction the analyst could not carry out, and a conflict no description settles, hold no Task and are filed once."""
import hashlib
import tempfile
import unittest
from unittest.mock import Mock

from kit.runtime import analyst, correction_release as cr
from kit.runtime.admission import LaunchHeld
from kit.runtime.authority import canonical
from test_effects import MemoryStore

DEPENDENCY = dict(issue=7, criterion=1, reason="#342 has a native dependency on #7 but no source shows its input.",
                  conflict="dependency-conflict", affected=[7, 342])
WORDING = dict(issue=7, criterion=1, reason="Criterion 1 is vague.")
CONTRADICTION = dict(issue=7, criterion=2, reason="Criterion 2 contradicts the prototype.", conflict="contradiction", affected=[7])


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = MemoryStore()
        self.store.state.update(project="o/r", owner=dict(machine="m"), epoch=1,
                                tasks={"7": dict(stage="plan", criteria=["Do it."])})
        self.cfg = dict(machine="m", witness=temp.name + "/head")
        self.binding = dict(slug="o/r", root=".", project=dict(tracker=dict(requirementCoverage=True)))
        self.digest = hashlib.sha256(canonical(["Do it."])).hexdigest()

    def verdict(self, *gaps):
        return dict(requirement=2, ready=False, next="correct-requirement", receipt="r", taskCriteria={"7": self.digest},
                    findings=[], delivers={"7": [1, 2]}, gaps=list(gaps))

    def review(self, *gaps):
        return analyst.require_task_review(self.cfg, self.store, self.binding, 7, lambda: True, None,
                                           ready=Mock(return_value=dict(ready=True, size=dict(requirement=2), gaps=[])),
                                           review=Mock(return_value=self.verdict(*gaps)), correct=Mock(return_value=None),
                                           file=lambda found: None)

    def test_an_unsupported_dependency_conflict_holds_no_untouched_task_and_is_filed_once(self):
        self.assertTrue(self.review(DEPENDENCY)["ready"])
        found = self.store.state["incidentalFindings"]
        self.assertEqual([(i["issue"], i["status"], i["source"]) for i in found.values()], [(7, "awaiting-architect", "requirement-correction/2")])
        tip = self.store.read()[0]
        self.assertTrue(self.review(DEPENDENCY)["ready"])
        self.assertEqual((self.store.read()[0], len(found)), (tip, 1), "an idle pass writes nothing and files nothing twice")

    def test_a_wording_gap_still_holds_until_released_and_a_contradiction_never_is(self):
        with self.assertRaises(LaunchHeld):
            self.review(WORDING)
        cr.release(self.cfg, self.store, self.binding, lambda: True, 2, 7, [dict(issue=7, reason=WORDING["reason"])], [], "criterion 1 vague")
        self.assertTrue(self.review(dict(WORDING, reason="Criterion 1 does not say which text.")) ["ready"])
        with self.assertRaises(LaunchHeld):
            self.review(CONTRADICTION)
