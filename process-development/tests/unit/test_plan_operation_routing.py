"""A delivery review whose only finding is a plan operation that cannot pass goes back to the architect who wrote it."""
import json
from pathlib import Path
import unittest
from unittest.mock import Mock

from kit.runtime.delivery_publish import publish
from kit.runtime.operational import draft_brief
from kit.runtime.plans import read_plan, save_bytes

import test_delivery_publish as base

OPERATION = ("G12 / required plan operation O2: the filtered test command exited 1. All 14 assertions passed, but function "
             "coverage was 43.75% against 100%. Verify the required invocation exits 0 at the submitted head.")
CODE = "G13: the card title measures 12px, not 14px."
TABLE = ("| Gate | Result | Evidence |\n|---|---|---|\n| G1 | BLOCKED | PR head verification pending publication. |\n"
         "| G12 | FAIL | Local checks executed; plan O2 filtered command failed global coverage. |\n")
OTHER_ROW = TABLE + "| G13 | FAIL | The card title measured 12px. |\n"
RISK = ("G20 PR metadata: assessments.risk.rationale attributes R2 to authorization changes. All 17 changed paths are markup.")


class PlanOperationRoutingTests(unittest.TestCase):
    def setUp(self):
        base.DeliveryPublishTests.setUp(self)
        self.issue, self.head = str(self.row["issue"]), self.row["head"]
        self.archive = Path(self.cfg["witness"]).with_suffix(".review-evidence")
        self.db.state.update(epoch=1, issueTeams={self.issue: "lead"}, stages={},
                             tasks={self.issue: dict(stage="complete", active=None, artifact="dev", rechecks={},
                                                     approvedPlan="a" * 64, candidatePlan="a" * 64, criteria=["c"],
                                                     publication=dict(pr=50, head=self.head),
                                                     completionCheck=dict(next="complete", pr=50, head=self.head))})
        self.db.state["actions"].update(dev=dict(head=self.head), lead=dict(epoch=1, status="acknowledged"))

    def verdict(self, findings, *, table=TABLE, result="passed", again=False):
        packet = json.loads(json.dumps(self.packet))
        packet["pull"]["body"] = table
        evidence = save_bytes(self.archive, json.dumps(packet).encode())
        answer = dict(self.answer, evidence=evidence, findings=findings,
                      criteria=[dict(number=1, result=result, evidence="test output")])
        name = ("b" if again else "a") * 64
        action = dict(self.action, id=name, evidence=evidence, disposition="revision-required",
                      assessment=save_bytes(self.archive, json.dumps(answer).encode()))
        self.row.update(evidence=evidence)
        self.db.state["actions"][name] = action
        self.db.state["jobs"][self.slot]["preparations"][self.issue].update(evidence=evidence)
        self.db.state["jobs"][self.slot].pop("verdicts", None)
        write = Mock(return_value=dict(status="Not Ready", head=self.head, pr=50, issue=self.row["issue"]))
        self.assertTrue(publish(self.cfg, self.db, lambda: True, self.slot, self.row, name, measure=Mock(return_value=packet),
                                write=write))
        return self.db.state["tasks"][self.issue], name

    def test_a_plan_operation_finding_with_every_criterion_passed_returns_the_plan_to_the_architect_once(self):
        task, name = self.verdict([OPERATION])
        self.assertEqual((task["stage"], "approvedPlan" in task, task["candidatePlan"]), ("plan", False, "a" * 64))
        self.assertEqual((task["planReturn"]["kind"], task["planReturn"]["operation"]), ("operation", "O2"))
        self.assertEqual((task.get("correction"), task.get("gateCorrection"), task.get("gateDecision")), (None, None, None))
        self.assertEqual((task["rechecks"]["qa"], task["rechecks"]["completion"]), (name, name))
        brief = json.loads(read_plan(Path(self.cfg["witness"]).with_suffix(".pr-evidence"), task["planReturn"]["answer"]))
        self.assertEqual((brief["findings"], brief["operation"], brief["head"]), ([OPERATION], "O2", self.head))
        held = json.loads(json.dumps(task))
        again, _ = self.verdict([OPERATION], again=True)
        self.assertEqual(again, held)

    def test_the_same_finding_on_the_same_head_after_the_plan_was_corrected_goes_to_the_governor_as_one_case(self):
        task, _ = self.verdict([OPERATION])
        task.update(stage="complete", approvedPlan="b" * 64, candidatePlan="b" * 64)
        task.pop("planReturn")
        task, name = self.verdict([OPERATION], again=True)
        decision = task["gateDecision"]
        self.assertEqual((task["stage"], decision["gate"], decision["head"], decision["receipt"]),
                         ("adjudicate-delivery-gate", "delivery-review", self.head, name))
        packet = json.loads(read_plan(Path(self.cfg["witness"]).with_suffix(".pr-evidence"), decision["digest"]))
        self.assertEqual((packet["findings"], packet["operation"]), ([OPERATION], "O2"))

    def test_a_failed_criterion_or_a_failed_code_row_beside_the_operation_finding_goes_to_development(self):
        task, _ = self.verdict([OPERATION], result="failed")
        self.assertEqual((task["stage"], "planReturn" in task), ("development", False))
        task.update(stage="complete")
        task.pop("gateCorrection")
        task, _ = self.verdict([OPERATION, CODE], table=OTHER_ROW, again=True)
        self.assertEqual((task["stage"], "planReturn" in task), ("development", False))

    def test_a_failed_row_that_names_no_plan_operation_and_a_risk_finding_keep_their_routes(self):
        task, _ = self.verdict(["QA gate G12 is recorded as FAIL. The plan's own command exited 1."])
        self.assertEqual((task["stage"], "planReturn" in task), ("development", False))
        task.update(stage="complete")
        task.pop("gateCorrection")
        task, _ = self.verdict([RISK], table="", again=True)
        self.assertEqual((task["stage"], "planReturn" in task, task["riskRecheck"]["head"]), ("conformance", False, self.head))

    def test_the_architect_is_told_the_operation_and_given_the_finding_verbatim_in_the_correction_file(self):
        task, _ = self.verdict([OPERATION])
        said, correction = draft_brief(self.cfg, dict(planReturn=task["planReturn"]))
        self.assertIn("O2", said)
        self.assertEqual((correction["kind"], correction["operation"], correction["findings"]), ("plan-operation", "O2", [OPERATION]))
        self.assertEqual([row["row"] for row in correction["gateRows"]], ["G12"])
