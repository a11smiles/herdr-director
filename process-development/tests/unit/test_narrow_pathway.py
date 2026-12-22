"""The whole path of a narrow correction on one real temporary repository: the measured correction, the Task's routing past
conformance and QA, the handoff, publication and completion validators, and the QA gate the delivery review reads; then
the same path with a forged record, which stops at the first validator."""
import runtime_loaded  # noqa: F401
import copy
import io
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import test_qa_gate_check as qg
from test_narrow_gates import FIXTURE_POLICY, COPILOT
from kit.runtime import narrow_correction as nc, pull_review, task_completion, task_publication, workflow, worker_receipts
from kit.runtime.dispatch import Refused


class Pathway(qg.Fixture):
    def setUp(self):
        super().setUp()
        self.repo = qg.Git(self.base / "whole")
        self.repo.write(".process/project.json", json.dumps(FIXTURE_POLICY))
        self.repo.commit("project")
        self.repo.git("push", "-q", "origin", "main")
        self.repo.git("fetch", "-q", "origin")
        self.approved = self.repo.branch(**{"docs__x.md": "".join(f"line {i}\n" for i in range(1, 21))})
        self.repo.write("docs/x.md", "".join(f"line {i}\n" for i in range(1, 21)).replace("line 10\n", "line 10 corrected\n"))
        self.head = self.repo.commit("correction")
        self.repo.git("push", "-q", "origin", "HEAD:refs/heads/feature")
        self.root = str(self.repo.repo)
        row = dict(thread="T1", path="docs/x.md", line=11, side="RIGHT", author=COPILOT, body="x")
        self.round = dict(gate="threads", checks=[], mapped=True, head=self.approved, threads=[row])
        self.state = self.world()

    def world(self):
        actions = {}
        for stage in ("conformance", "qa"):
            actions[stage] = dict(id=stage, issue=7, stage=stage, status="settled", disposition="approved", inputHead=self.approved,
                                  plan="P", texts=None, assessment="qa-digest" if stage == "qa" else None)
        actions["d1"] = dict(id="d1", issue=7, stage="development", status="settled", disposition="approved", gateEvidence="g",
                             inputHead=self.approved, head=self.head)
        task = dict(approvedPlan="P", textDigest=None, stage="development", artifact="d1", active=None, correction="g", resolved=[],
                    rechecks={}, publication=dict(pr=5, head=self.approved), qaReceipt="qa", prReceipt="pr",
                    gateCorrection=dict(head=self.approved, digest="g"))
        return dict(actions=actions, stages={"7/conformance": ["conformance"], "7/qa": ["qa"], "7/development": ["d1"]}, tasks={"7": task})

    def decide(self):
        entry, line = nc.decide(self.state, 7, self.state["tasks"]["7"], self.state["actions"]["d1"], self.repo.repo, [self.round], self.head)
        return entry, line

    def settle(self, forge=False):
        entry, line = self.decide()
        self.assertIn("narrow (", line)
        if forge:
            entry = dict(entry, lines=1)
        self.state["actions"]["d1"]["narrow"] = entry
        task = self.state["tasks"]["7"]
        workflow.close_correction(task, "d1", nc.accept(self.state, 7, task, self.state["actions"]["d1"]))
        task.update(stage="conformance", correction=None)
        workflow.advance_held(self.state, 7, task)
        return task

    def handoff(self):
        return dict(issue=7, head=self.head, qa="qa-digest", branch="task-7", title="[t] x", body="the QA report")

    def test_a_narrow_correction_goes_from_the_correction_to_the_gate_without_a_review(self):
        task = self.settle()
        self.assertEqual(task["stage"], "completion")
        self.assertEqual(task["rechecks"], {"completion": "d1"})
        getattr(worker_receipts, "verify_pr_handoff")(self.state, dict(issue=7, inputHead=self.head), self.handoff())
        qa_report = dict(issue=7, head=self.approved, plan="P", report="the QA report", criteria=[])
        plans = lambda storage, digest: json.dumps(self.handoff() if digest == "h" else qa_report).encode()
        self.state["actions"]["pr"] = dict(id="pr", stage="completion", status="settled", disposition="approved", assessment="h",
                                           issue=7, inputHead=self.head)
        task["stage"] = "publish-task-pr"
        with patch.object(task_publication, "read_plan", plans):
            self.assertEqual(task_publication.verified_handoff(self.state, 7, dict(revision=self.head), "s", "q")[3]["head"], self.approved)
        with patch.object(task_completion, "read_plan", plans):
            self.assertEqual(task_completion.signed_qa_report(self.state, 7, task, "q", self.head)[2]["head"], self.approved)
        measured = []
        measure = nc.measuring(self.state, 7, self.head, lambda *a, **kw: measured.append(kw))
        measure(1)
        self.assertEqual(measured, [{"approved": self.approved}])

    def test_the_same_path_with_a_forged_record_stops_at_the_first_validator(self):
        task = self.settle(forge=True)
        self.assertNotIn("narrow", task)
        self.assertEqual(task["stage"], "conformance")
        with self.assertRaises(Refused):
            getattr(worker_receipts, "verify_pr_handoff")(self.state, dict(issue=7, inputHead=self.head), self.handoff())
        measure = lambda *a, **kw: kw
        self.assertIs(nc.measuring(self.state, 7, self.head, measure), measure)

    def test_a_wide_correction_is_not_narrow_and_is_reviewed_again(self):
        self.repo.write("docs/x.md", "".join(f"line {i}\n" for i in range(1, 21)).replace("line 20\n", "line 20 moved\n"))
        self.head = self.repo.commit("elsewhere")
        self.state["actions"]["d1"]["head"] = self.head
        entry, line = self.decide()
        self.assertIsNone(entry)
        self.assertIn("not narrow (a change at docs/x.md:", line)


if __name__ == "__main__":
    unittest.main()
