import json
import unittest

from kit.runtime.metadata_correction import editable_finding


class ArchitectMetadataRoutingTests(unittest.TestCase):
    architect = dict(id="chief", role="application-architect", model="test", harness="Codex")

    def eligible(self, agents, assessor, finding="- assessments.risk.level R0 is below the floor"):
        block = dict(agents=agents, assessments=dict(risk=dict(level="R0", assessor=assessor)))
        body = "<!-- pr-metadata:\n"+json.dumps(block)+"\n-->"
        return editable_finding(dict(body=body, validator=finding), self.architect)

    def test_architect_can_correct_its_own_risk_rating_or_an_unassigned_assessment(self):
        self.assertTrue(self.eligible([self.architect], "chief"))
        self.assertTrue(self.eligible([], "unknown"))

    def test_another_assessors_rating_and_a_required_security_review_stay_with_their_owner(self):
        self.assertFalse(self.eligible([self.architect], "security"))
        self.assertFalse(self.eligible([self.architect], "chief",
                         "- assessments.risk.level needs a completed security review"))

    def test_an_unreadable_agent_roster_requires_adjudication_instead_of_retrying_publication(self):
        for agents in (None, {}, [dict(self.architect, id=[]) ]):
            with self.subTest(agents=agents):
                self.assertFalse(self.eligible(agents, "unknown"))
