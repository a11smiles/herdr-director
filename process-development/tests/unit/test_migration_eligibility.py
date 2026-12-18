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
                   dict(pendingChecks=["ci"]), dict(missingQa=None)]
        for change in blocked:
            with self.subTest(change=change):
                self.assertFalse(eligible(pull(**change)))
        for gate in ("approved", "scope", "conforms"):
            broken = pull()
            broken["planGate"][gate] = False
            with self.subTest(gate=gate):
                self.assertFalse(eligible(broken))
        self.assertFalse(eligible({}))
        # open threads, a conflict and a head its code reviewer has not reviewed are gates the completion reports
        # with an owner each, not the end of the handoff
        for change in (dict(unresolved=["t"]), dict(mergeable="CONFLICTING"), dict(reviewedHead=None)):
            with self.subTest(change=change):
                self.assertTrue(eligible(pull(**change)))
        self.assertFalse(eligible(dict(pull(), planGate=None)))


if __name__ == "__main__":
    unittest.main()
