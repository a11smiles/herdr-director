"""A Not Ready that says the delivered work itself fails a QA row goes to a developer, not round again."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

import test_delivery_publish as base
from kit.runtime.delivery_publish import publish_locked
from kit.runtime.delivery_review import rerun_owed
from kit.runtime.plans import read_plan,save_bytes

TABLE = ("| Gate | Result | Evidence |\n|---|---|---|\n| G1 | BLOCKED | PR head verification pending publication. |\n"
         "| G11 | PASS | Prior comparisons remain present. |\n| G12 | FAIL | Local checks executed; plan O2 filtered command failed global coverage. |\n"
         "| G17 | BLOCKED | Hosted verification pending publication. |\n")
WAITING = TABLE.replace("| G12 | FAIL |","| G12 | PASS |")
FINDING = ("QA gate G12 is recorded as FAIL. At the reviewed head the plan's own command exited 1: function coverage 43.75% "
           "against the 100% threshold.")


class FailedRowReview(unittest.TestCase):
    def setUp(self):
        base.DeliveryPublishTests.setUp(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.head = self.row["head"]

    def arm(self, body, disposition="revision-required", findings=(FINDING,), result="passed"):
        """The review's recorded shape: every written criterion passed, the finding is free text, the QA table is in the body."""
        archive = Path(self.cfg["witness"]).with_suffix(".review-evidence")
        packet = json.loads(json.dumps(self.packet))
        packet["pull"]["body"] = body
        self.packet = packet
        evidence = save_bytes(archive, json.dumps(packet).encode())
        answer = dict(self.answer, evidence=evidence, findings=list(findings),
                      criteria=[dict(number=1, result=result, evidence="test output")])
        self.row.update(evidence=evidence)
        self.action.update(evidence=evidence, disposition=disposition, assessment=save_bytes(archive, json.dumps(answer).encode()))
        state = self.db.state
        state["actions"][self.action["id"]] = self.action
        state["jobs"][self.slot]["preparations"][str(self.row["issue"])].update(evidence=evidence)
        state["jobs"][self.slot]["candidates"] = [self.row]
        state["actions"]["dev"] = dict(head=self.head, issue=self.row["issue"], stage="development")
        state["tasks"] = {str(self.row["issue"]): dict(stage="complete", artifact="dev", active=None,
                          publication=dict(pr=50, head=self.head), criteria=["c"], completionCheck=dict(next="complete"))}
        state["stages"] = {f"{self.row['issue']}/delivery-review": [self.action["id"]]}
        state["landedTasks"] = {}
        return self.task

    @property
    def task(self):
        return self.db.state["tasks"][str(self.row["issue"])]

    def publish(self):
        good = dict(status="Not Ready", head=self.head, pr=50, issue=self.row["issue"])
        return publish_locked(self.cfg, self.db, lambda: True, self.slot, self.row, self.action["id"],
                              Mock(return_value=self.packet), Mock(return_value=good))

    def test_failed_qa_row_returns_the_task_to_development_with_the_findings_as_the_brief(self):
        self.arm(TABLE)
        self.assertTrue(self.publish())
        task = self.task
        self.assertEqual(task["stage"], "development")
        self.assertNotIn("gateRechecked", task)
        self.assertEqual(task["gateCorrection"]["head"], self.head)
        brief = json.loads(read_plan(Path(self.cfg["witness"]).with_suffix(".pr-evidence"), task["correction"]))
        self.assertIn("G12", json.dumps(brief))
        self.assertIn("43.75%", json.dumps(brief))
        self.assertNotIn("G17", json.dumps(brief["gateRows"]))
        last = self.db.state["actions"][self.action["id"]]
        self.assertIsNone(rerun_owed(self.db.state, self.row["issue"], last, self.slot))
        self.assertNotIn("ownerDecision", task)

    def test_rows_that_only_wait_for_publication_keep_todays_handling(self):
        self.arm(WAITING)
        self.assertTrue(self.publish())
        task = self.task
        self.assertEqual(task["stage"], "verify-task-completion")
        self.assertEqual(task["gateRechecked"], self.action["id"])
        self.assertNotIn("correction", task)

    def test_the_same_head_and_findings_after_an_undelivered_turn_are_not_sent_twice(self):
        self.arm(TABLE)
        self.assertTrue(self.publish())
        first = dict(self.task)
        self.task.update(stage="complete")
        self.db.state["jobs"][self.slot].pop("verdicts")
        self.assertTrue(self.publish())
        task = self.task
        self.assertEqual(task["correction"], first["correction"])
        self.assertEqual(task.get("ownerTurns"), first.get("ownerTurns"))
        self.assertEqual(task["stage"], "complete")

    def test_ready_is_unchanged(self):
        self.arm(TABLE, disposition="approved", findings=())
        good = dict(status="Ready", head=self.head, pr=50, issue=self.row["issue"])
        self.assertTrue(publish_locked(self.cfg, self.db, lambda: True, self.slot, self.row, self.action["id"],
                                       Mock(return_value=self.packet), Mock(return_value=good)))
        self.assertEqual(self.task["stage"], "complete")
        self.assertNotIn("correction", self.task)
