"""What a worker's private grant contains for its stage, and the guard rails on receipts read back from it."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime.dispatch import Refused
from kit.runtime.worker_receipts import (ReceiptCollector, action_area, issue_grant, load_review, receive, source_for,
                                         verify_pr_handoff, verify_qa_report)
from test_effects import MemoryStore

PLAN = b"## Scope\n\n- `a.py`\n\n## Criterion 1\n\n> Do the one thing.\n\nEdit a.py to do it.\n"
CRITERIA = ["Do the one thing."]


class GrantFixture(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.cfg = dict(project="r", machine="m", checkoutRoot=str(self.root), workerImage="image")
        self.counter = 0

    def grant(self, stage, argv=("docker", "run", "image"), cfg=None, **options):
        self.counter += 1
        action = dict(dict(id=("%064x" % self.counter), epoch=1, issue=7, stage=stage), **options.pop("action", {}))
        area = action_area(cfg or self.cfg, action["id"])
        area.mkdir()
        command = issue_grant(cfg or self.cfg, action, list(argv), **options)
        return area / "grant", command


class IssueGrantTests(GrantFixture):
    def test_each_stage_receives_only_the_read_only_inputs_its_assignment_supplies(self):
        grant, command = self.grant("development", base="b" * 40, lane="Standard", action=dict(
            existingPr=81, inputHead="c" * 40, proofAssignment=dict(case="x")), cases=dict(c=1),
            correction=dict(fix="y"), proof_evidence=b"proof", prior_handoff=b"{}")
        assignment = json.loads((grant / "assignment.json").read_text())
        self.assertEqual((assignment["pr"], assignment["head"], assignment["stage"]), (81, "c" * 40, "development"))
        self.assertEqual((grant / "commit-lane").read_text(), "Standard")
        self.assertEqual((grant / "base").read_text(), "b" * 40 + "\n")
        self.assertTrue((grant / "attribution-required").exists())
        for name, expected in (("case-evidence.json", dict(c=1)), ("correction.json", dict(fix="y")),
                               ("proof-assignment.json", dict(case="x"))):
            self.assertEqual(json.loads((grant / name).read_text()), expected)
            self.assertEqual((grant / name).stat().st_mode & 0o777, 0o444)
        self.assertEqual((grant / "proof-evidence.json").read_bytes(), b"proof")
        self.assertEqual((grant / "prior-pr.json").read_bytes(), b"{}")
        self.assertIn("--label", command)
        self.assertTrue(any(part.startswith("--mount") or "target=/run/process-grant" in part for part in command))
        with self.assertRaisesRegex(Refused, "invalid Task risk lane"):
            self.grant("development", base="b" * 40, lane="Critical")
        plain, _ = self.grant("development", base="b" * 40)
        self.assertFalse((plain / "commit-lane").exists())
        self.assertFalse((plain / "case-evidence.json").exists())

    def test_review_stages_receive_the_plan_its_steps_criteria_history_and_qa_inputs(self):
        history = [dict(reviewedPlan=PLAN.decode(), plan="p" * 64, references=["r/1"],
                        finding=dict(kind="criterion-gap", criterion=CRITERIA[0], expected="e", observed="o"))]
        grant, _ = self.grant("plan", plan=PLAN, criteria=CRITERIA, review_history=history, qa=b'{"qa":1}')
        for name in ("plan.md", "review-steps.json", "review-input.json", "criteria.json", "review-history.json",
                     "review-changes.json", "qa.json", "process-worker"):
            self.assertTrue((grant / name).exists(), name)
        self.assertEqual(json.loads((grant / "criteria.json").read_text()), CRITERIA)
        self.assertEqual(len(json.loads((grant / "review-changes.json").read_text())), 1)
        qa, _ = self.grant("qa", plan=PLAN, criteria=CRITERIA, qa_commands=[["pytest"]], review_history=history)
        self.assertEqual(json.loads((qa / "qa-commands.json").read_text()), [["pytest"]])
        self.assertTrue((qa / "review-steps.json").exists())
        for absent in ("review-input.json", "review-changes.json"):
            self.assertFalse((qa / absent).exists(), absent)
        conformance, _ = self.grant("conformance", plan=PLAN, criteria=CRITERIA)
        self.assertTrue((conformance / "review-steps.json").exists())

    def test_filing_refinement_and_coaching_workers_receive_their_grammar_and_attribution_helpers(self):
        grant, _ = self.grant("backlog-filing")
        grammar = json.loads((grant / "filing-format.json").read_text())
        self.assertEqual(set(grammar), {"heading", "nextHeading", "criterion", "conjunction", "outcomeStart"})
        grant, _ = self.grant("refinement")
        self.assertTrue(json.loads((grant / "scope-format.json").read_text()))
        cfg = dict(self.cfg, targets=dict(qa=dict(role="qa-role"), completion=dict(role="pr-role")))
        for stage, role in (("coaching-qa", "qa-role"), ("coaching-metadata", "pr-role")):
            grant, command = self.grant(stage, argv=("docker", "run", "image", "codex"), cfg=cfg)
            source = json.loads((grant / "coaching-source.json").read_text())
            self.assertEqual(source, dict(harness="codex", role=role))
            self.assertIn("--env=PROCESS_ROLE=" + role, command)
            self.assertIn("--env=PROCESS_COACHING_HOME=/tmp", command)
            self.assertTrue((grant / "coaching-events.js").exists())
        grant, command = self.grant("native-review", action=dict(reviewStage="plan"))
        self.assertFalse((grant / "coaching-source.json").exists())
        self.assertEqual(command[command.index("image") - 1:][:1], ["--env=HC_TERMINAL_ID"])


class ReceiptGuardTests(GrantFixture):
    def test_stored_findings_and_task_sources_are_trusted_only_when_they_match_their_receipts(self):
        area = action_area(self.cfg, "a" * 64)
        area.mkdir()
        raw = json.dumps(dict(kind="extra-step")).encode()
        import hashlib
        digest = hashlib.sha256(raw).hexdigest()
        (area / ("finding-" + digest)).write_bytes(raw)
        self.assertEqual(load_review(self.cfg, dict(id="a" * 64, finding=digest)), dict(kind="extra-step"))
        (area / ("finding-" + "0" * 64)).write_bytes(raw)
        for finding, message in (("short", "invalid recorded review finding"), ("0" * 64, "differs from the signed review")):
            with self.subTest(finding), self.assertRaisesRegex(Refused, message):
                load_review(self.cfg, dict(id="a" * 64, finding=finding))
        with self.assertRaisesRegex(Refused, "invalid worker action"):
            action_area(self.cfg, "short")
        cfg = dict(self.cfg, taskSources={"7": dict(repository="/repo", revision="r")})
        state = dict(tasks={"7": {}, "8": dict(launchAdmission=dict(source=dict(ref="refs/heads/main", revision="c" * 40))),
                            "9": dict(artifact="a" * 64)}, actions={"a" * 64: dict(head="h" * 40, issue=9,
                            stage="development", disposition="approved")})
        self.assertEqual(source_for(cfg, state, 7), dict(repository="/repo", revision="r"))
        self.assertTrue(source_for(cfg, state, 9)["repository"].endswith("verified-" + "h" * 40 + ".git"))
        state["actions"]["a" * 64]["issue"] = 8
        with self.assertRaisesRegex(Refused, "does not belong to this task"):
            source_for(cfg, state, 9)
        with patch("kit.runtime.worker_receipts.materialize_source", return_value="materialized") as materialize:
            self.assertEqual(source_for(cfg, state, 8), "materialized")
        materialize.assert_called_once_with(cfg, dict(ref="refs/heads/main", revision="c" * 40))

    def test_a_pr_handoff_and_qa_report_must_match_the_approved_task_head_plan_and_criteria(self):
        qa = dict(assessment="q" * 64, status="settled", disposition="approved", inputHead="h" * 40)
        state = dict(tasks={"7": dict(qaReceipt="qa", artifact="art", approvedPlan="p" * 64, criteria=CRITERIA,
                                      probeContracts=[dict(id="case", caseCheck=True)])},
                     actions=dict(qa=qa, art=dict(head="h" * 40)))
        action = dict(issue=7, inputHead="h" * 40, plan="p" * 64)
        report = dict(issue=7, head="h" * 40, qa="q" * 64, branch="feature/x", title="[T] Title", body="Body")
        verify_pr_handoff(state, action, report)
        for change in (dict(extra=1), dict(issue=8), dict(branch="-x"), dict(branch="refs/heads/x"), dict(branch=""),
                       dict(title="no brackets"), dict(body=" "), dict(qa="z" * 64)):
            with self.subTest(change), self.assertRaisesRegex(Refused, "architect PR handoff must identify"):
                verify_pr_handoff(state, action, dict(report, **change))
        with self.assertRaisesRegex(Refused, "architect PR handoff must identify"):
            verify_pr_handoff(state, action, [])
        with self.assertRaisesRegex(Refused, "invalid branch name"):
            verify_pr_handoff(state, action, dict(report, branch="bad..name"))
        state["tasks"]["7"].pop("probeContracts")
        good = dict(issue=7, head="h" * 40, plan="p" * 64, report="Verified.",
                    criteria=[dict(criterion=CRITERIA[0], evidence="Observed.")])
        verify_qa_report(state, action, good)
        for change in (dict(issue=8), dict(head="x"), dict(plan="z"), dict(report=" "), dict(extra=1),
                       dict(criteria=[]), dict(criteria=[dict(criterion="Other.", evidence="e")]),
                       dict(criteria=[dict(criterion=CRITERIA[0], evidence=" ")]),
                       dict(criteria=[dict(criterion=CRITERIA[0])])):
            with self.subTest(change), self.assertRaises(Refused):
                verify_qa_report(state, action, dict(good, **change))
        state["tasks"]["7"]["probeContracts"] = [dict(id="case", caseCheck=True)]
        for cases in (None, dict(case=dict(head="x")), dict(other=dict(head="h" * 40))):
            with self.subTest(cases), self.assertRaisesRegex(Refused, "broker observations at the assigned head"):
                verify_qa_report(state, action, good, cases)
