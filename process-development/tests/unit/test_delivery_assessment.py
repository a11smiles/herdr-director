"""A signed delivery assessment must cover every criterion and agree with the measured evidence."""
import copy
import unittest

from kit.runtime.delivery_review import verify_assessment
from kit.runtime.dispatch import Refused

HEAD = "a" * 40
ACTION = dict(issue=9, pr=19, head=HEAD, evidence="e" * 64)


def packet():
    return dict(task=dict(criteria=[dict(number=1), dict(number=2)], criterionProblems=[]),
                qaGate=dict(required=True, passed=True), exemptions=dict(required=False, eligible=False),
                trunk=dict(required=False, passed=False), provenance=dict(required=False),
                pull=dict(unresolved=[], draft=False, state="OPEN", mergeable="MERGEABLE", pendingChecks=[]),
                metadata=dict(current=True, valid=True))


def answer(**changes):
    base = dict(ACTION, criteria=[dict(number=1, result="passed", evidence="seen"), dict(number=2, result="passed", evidence="seen")],
                checks=["unit"], findings=[])
    return dict(base, **changes)


class VerifyAssessmentTests(unittest.TestCase):
    def refused(self, message, mutate=None, assessment=None, outcome="approved", manual=None):
        measured = packet()
        if mutate:
            mutate(measured)
        if manual is not None:
            measured["provenance"]["manual"] = manual
        with self.assertRaisesRegex(Refused, message):
            verify_assessment(measured, ACTION, assessment if assessment is not None else answer(), outcome)

    def test_the_assessment_shape_must_identify_its_evidence_and_review_every_criterion(self):
        verify_assessment(packet(), ACTION, answer(), "approved")
        self.refused("pending CI", lambda p: p["pull"].update(pendingChecks=["ci"]))
        self.refused("pending CI", lambda p: p["pull"].update(checkRollup="EXPECTED"))
        self.refused("identify its assigned evidence", assessment=answer(extra=1))
        self.refused("identify its assigned evidence", assessment=answer(head="b" * 40))
        self.refused("cover every written criterion", assessment=answer(criteria="all"))
        self.refused("cover every written criterion", assessment=answer(criteria=[dict(number=2, result="passed", evidence="x")]))
        base = answer()["criteria"]
        for row in (dict(number=1, result="maybe", evidence="x"), dict(number=1, result="passed", evidence=" "),
                    dict(number=1, result="passed", evidence=3), dict(number=1, result="passed", evidence="x", extra=1)):
            self.refused("requires its result and evidence", assessment=answer(criteria=[row, base[1]]))
        for checks, findings in (([], []), ("unit", []), (["unit"], "none"), (["unit", " "], []), (["unit"], [3])):
            self.refused("verified checks and findings", assessment=answer(checks=checks, findings=findings))
        findings = answer(findings=["Missing test"])
        verify_assessment(packet(), ACTION, findings, "revision-required")
        self.refused("requires reported findings", assessment=answer(), outcome="revision-required")
        self.refused("requires reported findings", assessment=findings, outcome="rejected")

    def test_ready_conflicts_with_unverified_criteria_failed_gates_or_unverified_provenance(self):
        failed = answer(criteria=[dict(number=1, result="failed", evidence="x"), dict(number=2, result="passed", evidence="x")])
        self.refused("Ready conflicts", assessment=failed)
        self.refused("Ready conflicts", assessment=answer(findings=["open"]))
        for mutate in (lambda p: p["task"].update(criterionProblems=["x"]), lambda p: p["pull"].update(checkRollup="ERROR"),
                       lambda p: p["pull"].update(unresolved=[1]), lambda p: p["pull"].update(draft=True),
                       lambda p: p["pull"].update(state="CLOSED"), lambda p: p["pull"].update(mergeable="CONFLICTING"),
                       lambda p: p["qaGate"].update(passed=False), lambda p: p["exemptions"].update(required=True),
                       lambda p: p["trunk"].update(required=True), lambda p: p["provenance"].update(exit=1),
                       lambda p: p["metadata"].update(current=False), lambda p: p["metadata"].update(valid=False)):
            self.refused("Ready conflicts", mutate)
        optional = packet()
        optional["qaGate"] = dict(required=False, passed=False)
        optional["exemptions"] = dict(required=True, eligible=True)
        optional["trunk"] = dict(required=True, passed=True)
        optional["pull"]["checkRollup"] = "FAILURE"
        optional["pull"]["verifiedBillingChecks"] = True
        verify_assessment(optional, ACTION, answer(), "approved")
        claim = dict(claim="Signed by maintainer", verified=True, evidence="release record")
        with_claims = answer(provenance=[claim])
        measured = copy.deepcopy(packet())
        measured["provenance"]["manual"] = ["Signed by maintainer"]
        verify_assessment(measured, ACTION, with_claims, "approved")
        self.refused("identify its assigned evidence", manual=["Signed by maintainer"], assessment=answer())
        for decisions in ("none", [dict(claim="other", verified=True, evidence="x")], [dict(claim="Signed by maintainer", verified=1, evidence="x")],
                          [dict(claim="Signed by maintainer", verified=True, evidence=" ")],
                          [dict(claim="Signed by maintainer", verified=True, evidence="x", extra=1)]):
            self.refused("independent evidence citation", manual=["Signed by maintainer"], assessment=answer(provenance=decisions))
        self.refused("Ready conflicts", manual=["Signed by maintainer"],
                     assessment=answer(provenance=[dict(claim="Signed by maintainer", verified=False, evidence="x")]))


if __name__ == "__main__":
    unittest.main()
