"""A delivery review's Not Ready about the pull request's risk rationale goes to the risk recheck at the verdict."""
import json
import unittest
from pathlib import Path
from unittest.mock import Mock

from kit.runtime.delivery_publish import publish
from kit.runtime.plans import read_plan, save_bytes

import test_delivery_publish as base

RISK = ("G20 PR metadata: assessments.risk.rationale attributes R2 to authorization, persistence and deployment workflow "
        "changes. All 17 changed paths are site markup, SCSS and presentation JavaScript.")
LANE = "G20 PR body: the body has no Lane: line."


class DeliveryRiskRoutingTests(unittest.TestCase):
    """The fixture of the verdict publication, with the Task finished at `complete` on the published head."""

    def setUp(self):
        base.DeliveryPublishTests.setUp(self)
        self.issue, self.head = str(self.row["issue"]), self.row["head"]
        self.archive = Path(self.cfg["witness"]).with_suffix(".review-evidence")
        self.db.state.update(epoch=1, issueTeams={self.issue: "lead"}, stages={},
                             tasks={self.issue: dict(stage="complete", active=None, artifact="dev", rechecks={},
                                                     publication=dict(pr=50, head=self.head),
                                                     completionCheck=dict(next="complete", pr=50, head=self.head))})
        self.db.state["actions"].update(dev=dict(head=self.head), lead=dict(epoch=1, status="acknowledged"))

    def verdict(self, findings, *, results=("passed",), again=False):
        """Publish a Not Ready review with these findings; the Task's state afterwards."""
        criteria = [dict(number=1, result=result, evidence="read the page") for result in results]
        answer = dict(self.answer, criteria=criteria, findings=findings)
        digest = save_bytes(self.archive, json.dumps(answer).encode())
        name = ("b" if again else "a") * 64
        action = dict(self.action, id=name, disposition="revision-required", assessment=digest)
        self.db.state["actions"][name] = action
        self.db.state["jobs"][self.slot].pop("verdicts", None)
        write = Mock(return_value=dict(status="Not Ready", head=self.head, pr=50, issue=self.row["issue"]))
        self.assertTrue(publish(self.cfg, self.db, lambda: True, self.slot, self.row, name, measure=Mock(return_value=self.packet),
                                write=write))
        return self.db.state["tasks"][self.issue], name

    def test_a_finding_about_the_risk_rationale_asks_the_conformance_reviewer_and_not_a_developer(self):
        task, name = self.verdict([RISK])
        self.assertEqual((task["stage"], task["riskRecheck"]["head"], task["rechecks"]["conformance"]),
                         ("conformance", self.head, task["riskRecheck"]["digest"]))
        self.assertEqual((task.get("correction"), task.get("gateCorrection"), task.get("gateDecision")), (None, None, None))
        self.assertEqual(task["gateRechecked"], name)
        self.assertEqual((task["deliveryRisk"]["head"], task["deliveryRisk"]["state"]), (self.head, "asked"))

    def test_a_risk_finding_is_asked_once_for_a_head_and_its_digest_and_other_findings_go_the_installed_way(self):
        first, _ = self.verdict([RISK])
        self.assertEqual(first["stage"], "conformance")
        asked = dict(first["riskRecheck"])
        # the conformance reviewer answered and the completion check brought the Task back to `complete` on the same head
        first["stage"], first["rechecks"] = "complete", {}
        again, _ = self.verdict([RISK], again=True)
        self.assertEqual((again["stage"], again["riskRecheck"]), ("verify-task-completion", asked))
        again["stage"] = "complete"
        fresh, _ = self.verdict([LANE])
        self.assertEqual(fresh["stage"], "verify-task-completion")

    def test_a_risk_finding_after_the_recheck_the_completion_check_asked_goes_to_the_governor_as_one_case(self):
        task = self.db.state["tasks"][self.issue]
        task["riskRecheck"] = dict(head=self.head, digest="d" * 64, named=["the authorization area"])
        task, name = self.verdict([RISK])
        decision = task["gateDecision"]
        self.assertEqual((task["stage"], decision["gate"], decision["head"], decision["receipt"]),
                         ("adjudicate-delivery-gate", "risk", self.head, name))
        packet = json.loads(read_plan(Path(self.cfg["witness"]).with_suffix(".pr-evidence"), decision["digest"]))
        self.assertEqual(packet["findings"], [RISK])
        self.assertEqual(task["deliveryRisk"]["state"], "governor")

    def test_a_failed_criterion_still_goes_to_the_developer_with_the_risk_finding(self):
        task, _ = self.verdict([RISK], results=("failed",))
        self.assertEqual((task["stage"], "riskRecheck" in task), ("development", False))
