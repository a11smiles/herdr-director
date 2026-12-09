import unittest

from kit.runtime.dispatch import Refused
from kit.runtime.principal_review import verify_principal


class PrincipalAssessmentIdentityTests(unittest.TestCase):
    def setUp(self):
        self.action = dict(pr=35, head="a" * 40, evidence="b" * 64)
        self.packet = dict(pr=35, changes=[{"pr": 3}], assessor="assigned-principal")
        member = dict(assessor="assigned-principal", verdict="pass", findings=[])
        self.assessment = dict(self.action, results={"3": member})

    def test_passing_review_for_a_previous_train_head_cannot_settle_the_current_assignment(self):
        stale = dict(self.assessment, head="c" * 40)
        with self.assertRaisesRegex(Refused, "assigned evidence"):
            verify_principal(self.packet, self.action, stale, "approved")

    def test_aggregate_review_must_include_the_train_as_well_as_its_selected_members(self):
        packet = dict(self.packet, aggregate=True)
        with self.assertRaisesRegex(Refused, "exactly the selected PRs"):
            verify_principal(packet, self.action, self.assessment, "approved")
        member = self.assessment["results"]["3"]
        complete = dict(self.assessment, results={"3": member, "35": member})
        verify_principal(packet, self.action, complete, "approved")
