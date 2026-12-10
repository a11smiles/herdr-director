"""An existing handoff is eligible only when every original gate reports a complete verified state."""
import unittest

from kit.runtime.migration_completion import eligible


def pull(**delivery):
    return dict(planGate=dict(approved=True, scope=True, conforms=True),
                delivery=dict(dict(criteria=2, missingQa=[], qaWithoutExactHead=[], criterionProblems=[], reviewedHead="h",
                                   unresolved=[], pendingChecks=[], mergeable="MERGEABLE"), **delivery))


class EligibilityTests(unittest.TestCase):
    def test_each_missing_gate_makes_an_existing_handoff_ineligible(self):
        self.assertTrue(eligible(pull()))
        blocked = [dict(criteria=0), dict(missingQa=[3]), dict(qaWithoutExactHead=[1]), dict(criterionProblems=["x"]),
                   dict(reviewedHead=None), dict(unresolved=["t"]), dict(pendingChecks=["ci"]), dict(mergeable="CONFLICTING"),
                   dict(missingQa=None)]
        for change in blocked:
            with self.subTest(change=change):
                self.assertFalse(eligible(pull(**change)))
        for gate in ("approved", "scope", "conforms"):
            broken = pull()
            broken["planGate"][gate] = False
            with self.subTest(gate=gate):
                self.assertFalse(eligible(broken))
        self.assertFalse(eligible({}))
        self.assertFalse(eligible(dict(pull(), planGate=None)))


if __name__ == "__main__":
    unittest.main()
