"""Task completion evidence, QA and status writers, gate failures and early handoffs."""
from contextlib import nullcontext
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime import task_completion as completion
from kit.runtime.dispatch import Refused
from kit.runtime.plans import save_bytes
from kit.runtime.pull_review import ReviewChecksPending, ReviewTargetChanged
from kit.runtime.task_completion import (complete_task, completion_evidence, failed_completion_gates, task_status,
                                         write_qa, write_status)


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.head = "a" * 40
        self.state = dict(tasks={"7": dict(publication=dict(pr=77, head=self.head))})
        self.pull = dict(checkRollup="SUCCESS", pendingChecks=[], unresolved=[], mergeable="MERGEABLE")

    def evidence(self, *, state=None, status="In Progress", inspect=None, premises=None):
        reader = status if callable(status) else (lambda b, i: status)
        with patch("kit.runtime.case_evidence.decision_cases", return_value=premises or {}), \
                patch.object(completion, "hosted_checks_failed", side_effect=lambda pull: pull.get("failed", False)):
            return completion_evidence({}, state or self.state, 7, status=reader,
                                       inspect=inspect or Mock(return_value=self.pull))

    def test_every_unreadable_or_unfinished_observation_names_its_reason_and_a_good_one_passes(self):
        def broken(error):
            def raiser(*a):
                raise error
            return raiser
        rows = [
            ("tracker status unavailable", dict(status=broken(OSError()))),
            ("tracker status unavailable", dict(status=None)),
            ("no journaled task pull request", dict(state=dict(tasks={"7": {}}))),
            ("published head changed", dict(inspect=broken(ReviewTargetChanged("moved")))),
            ("pull request evidence unavailable", dict(inspect=broken(Refused("no")))),
        ]
        for reason, kwargs in rows:
            with self.subTest(reason):
                self.assertEqual(self.evidence(**kwargs)["reason"], reason)
        self.pull["failed"] = True
        self.assertEqual(self.evidence()["validation"], "failed")
        del self.pull["failed"]
        self.pull["pendingChecks"] = ["lint"]
        self.assertEqual(self.evidence()["validation"], "pending")
        self.pull.update(pendingChecks=[], checkRollup="FAILURE")
        self.assertEqual(self.evidence()["reason"], "final-head checks unavailable")
        self.pull["verifiedBillingChecks"] = ["billing"]
        self.assertEqual(self.evidence()["verifiedBillingChecks"], ["billing"])
        passed = self.evidence()
        self.assertEqual((passed["validation"], passed["checksVerified"], passed["completionRecorded"]), ("passed", True, False))

    def test_a_completion_premise_without_evidence_at_the_head_blocks_and_a_recorded_check_is_reported(self):
        premise = dict(status="open", owner="analyst", verification="Answer it.", head=self.head)
        blocked = self.evidence(premises=dict(p=premise))
        self.assertEqual((blocked["reason"], blocked["owner"]), ("completion premise lacks evidence at the published head", "analyst"))
        self.assertEqual(self.evidence(premises=dict(p=dict(premise, status="verified", head="b" * 40)))["owner"], "analyst")
        self.state["tasks"]["7"]["completionCheck"] = dict(head=self.head, next="complete")
        recorded = self.evidence(premises=dict(p=dict(premise, status="verified")))
        self.assertEqual((recorded["validation"], recorded["completionRecorded"]), ("passed", True))


class WriterTests(unittest.TestCase):
    def test_the_board_status_comes_from_the_project_item_and_missing_items_have_none(self):
        binding = dict(slug="o/r", project=dict(tracker=dict(owner="o", number=3, statusField="Status")))
        for item, expected in ((dict(status="Ready"), "Ready"), (None, None)):
            with self.subTest(item), patch.object(completion.runpy, "run_path", return_value=dict(project_item=lambda *a: item)):
                self.assertEqual(task_status(binding, 7), expected)

    def test_the_qa_ledger_writer_refuses_a_nonzero_exit(self):
        for code in (0, 3):
            with self.subTest(code), tempfile.TemporaryDirectory() as tmp, \
                    patch.object(completion.subprocess, "run", return_value=Mock(returncode=code)) as run:
                if code:
                    with self.assertRaisesRegex(Refused, r"needs readback \(exit 3\)"):
                        write_qa(dict(root=tmp), 7, b"{}")
                else:
                    write_qa(dict(root=tmp), 7, b"{}")
                self.assertEqual(run.call_args.args[0][1:3], ["apply-qa", "7"])

    def test_the_status_writer_runs_at_the_reviewed_head_and_must_echo_the_new_status(self):
        head = "a" * 40
        with tempfile.TemporaryDirectory() as tmp:
            calls = []
            def git(root, *args):
                calls.append(args)
                return head if args[0] == "rev-parse" else ""
            def run(reply):
                return patch.object(completion.subprocess, "run", return_value=reply)
            with patch.object(completion, "git", git), patch("kit.runtime.config.registered_program", return_value="/bin/writer"):
                fence = Mock()
                with run(Mock(returncode=0, stdout=b"#7 Status: Complete\n")):
                    write_status(dict(root=tmp), 7, "Complete", 77, head, fence)
                fence.assert_called_once()
                self.assertEqual([c[0] for c in calls], ["fetch", "rev-parse", "worktree", "worktree"])
                with run(Mock(returncode=0, stdout=b"nothing\n")), self.assertRaisesRegex(Refused, "needs readback"):
                    write_status(dict(root=tmp), 7, "Complete", 77, head, fence)
                calls.clear()
                with patch.object(completion, "git", lambda root, *a: "b" * 40), \
                        self.assertRaisesRegex(Refused, "head changed before running"):
                    write_status(dict(root=tmp), 7, "Complete", 77, head, fence)


class GateTests(unittest.TestCase):
    def test_each_failed_gate_is_named_and_provenance_follows_its_exit_or_requirement(self):
        def packet(**changes):
            base = dict(pull=dict(unresolved=[], mergeable="MERGEABLE", reviewedHead=True),
                        task=dict(criterionProblems=[]), metadata=dict(current=True, valid=True),
                        qaGate=dict(required=False), trunk=dict(required=False), exemptions=dict(required=False),
                        provenance=dict(exit=0))
            base.update(changes)
            return base
        with patch.object(completion, "hosted_checks_failed", return_value=False):
            self.assertEqual(failed_completion_gates(packet()), [])
            rows = [
                (dict(provenance=dict(exit=1)), ["provenance"]),
                (dict(provenance=dict(required=True)), ["provenance"]),
                (dict(qaGate=dict(required=True, passed=False), trunk=dict(required=True, passed=False)), ["qa", "trunk"]),
                (dict(exemptions=dict(required=True, eligible=False)), ["exemptions"]),
                (dict(metadata=dict(current=True, valid=False), task=dict(criterionProblems=["x"])), ["criteria", "metadata"]),
                (dict(pull=dict(unresolved=["t"], mergeable="CONFLICTING", reviewedHead=False)), ["threads", "mergeable", "reviewed"]),
            ]
            for change, expected in rows:
                with self.subTest(expected):
                    self.assertEqual(failed_completion_gates(packet(**change)), expected)
        with patch.object(completion, "hosted_checks_failed", return_value=True):
            self.assertEqual(failed_completion_gates(packet()), ["checks"])


class EarlyHandoffTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.storage = Path(tmp.name) / "qa"
        self.head = "a" * 40
        qa = dict(issue=7, head=self.head, report="Passed", plan="p", criteria=[dict(criterion="Met", evidence="ok")])
        self.qa = qa
        digest = save_bytes(self.storage, json.dumps(qa).encode())
        self.state = dict(tasks={"7": dict(publication=dict(pr=77, head=self.head), qaReceipt="r", approvedPlan="p")},
                          actions=dict(r=dict(stage="qa", disposition="approved", assessment=digest)))
        self.binding = dict(branch="main", project=dict(tracker=dict(
            completion=dict(status="Complete", finished=["Complete"]), openStatuses=["In Progress"])))
        self.pull = dict(base="main", state="OPEN", body="Passed", head=self.head, unresolved=[], pendingChecks=[])
        self.source = dict(criteria=[dict(number=1, text="Met")], criterionProblems=[], qaRecords={"1": dict(evidence=self.head + " ok")})

    def advance(self, **overrides):
        args = dict(inspect=Mock(return_value=self.pull), evidence=Mock(return_value=self.source), ledger=Mock(),
                    measure=Mock(), metadata=Mock(), refresh=Mock(), checkout=nullcontext, write=Mock(),
                    current_status=Mock(return_value="In Progress"))
        args.update(overrides)
        return complete_task(self.binding, self.state, 7, self.storage, self.storage, Mock(), **args)

    def test_a_mismatched_report_a_changed_pull_or_a_foreign_status_is_refused_or_reconciled(self):
        self.state["actions"]["r"]["stage"] = "review"
        with self.assertRaisesRegex(Refused, "requires the QA report"):
            self.advance()
        self.state["actions"]["r"]["stage"] = "qa"
        for change in (dict(body="other"), dict(state="CLOSED"), dict(base="dev")):
            with self.subTest(change), self.assertRaisesRegex(Refused, "changed after the architect handoff"):
                self.pull.update(self.pull, **change)
                try:
                    self.advance()
                finally:
                    self.pull.update(body="Passed", state="OPEN", base="main")
        self.assertEqual(self.advance(current_status=Mock(return_value="Blocked")),
                         dict(next="reconcile-task-status", head=self.head, status="Blocked"))
        self.source["criteria"][0]["text"] = "Different"
        self.assertEqual(self.advance()["next"], "reconcile-task-criteria")

    def test_pending_checks_and_a_pull_that_changes_during_refresh_stop_before_any_status_write(self):
        self.pull["pendingChecks"] = ["lint"]
        self.assertEqual(self.advance()["next"], "await-task-checks")
        self.pull["pendingChecks"] = []
        stale = dict(current=False, evidence=dict(risk=dict(intermediate=dict(verdict="not required"))))
        with patch.object(completion, "stale_domains", return_value=False):
            def refresh_then_close(*a, **k):
                self.pull["state"] = "CLOSED"
            with self.assertRaisesRegex(Refused, "changed during metadata refresh"):
                self.advance(metadata=Mock(return_value=stale), refresh=Mock(side_effect=refresh_then_close))
            self.pull["state"] = "OPEN"
            with self.assertRaisesRegex(Refused, "attribution differs after readback"):
                self.advance(metadata=Mock(return_value=stale))
        malformed = dict(malformed=True, validationReport="bad", evidence="e")
        write = Mock()
        with patch.object(completion, "metadata_finding", return_value=dict(next="correct-task-metadata")) as finding:
            result = self.advance(metadata=Mock(return_value=malformed), comment=Mock(return_value="sticky"), write=write)
            self.assertEqual(result["next"], "correct-task-metadata")
            with self.assertRaisesRegex(Refused, "changed before preparing the metadata correction"):
                bodies = iter([dict(self.pull), dict(self.pull, body="edited")])
                self.advance(metadata=Mock(return_value=malformed), comment=Mock(return_value="s"),
                             inspect=Mock(side_effect=lambda *a, **k: next(bodies)))
        write.assert_not_called()

    def test_security_followups_and_unconfirmed_completion_are_refused_before_success(self):
        intermediate = dict(verdict="passed")
        metadata = Mock(return_value=dict(current=True, valid=True, evidence=dict(risk=dict(intermediate=intermediate))))
        review = dict(head=self.head, base="b" * 40, verdict="pass", action="sec")
        self.pull.update(baseOid="b" * 40, unresolved=["thread"])
        self.state["tasks"]["7"]["securityReview"] = review
        archive = save_bytes(self.storage, json.dumps(dict(rechecks=["old"])).encode())
        self.state["actions"]["sec"] = dict(evidence=archive, assessment=archive)
        with patch.object(completion, "prior_security_findings", return_value=["new"]):
            with self.assertRaisesRegex(Refused, "security recheck assignment differs"):
                self.advance(metadata=metadata)
        with patch.object(completion, "prior_security_findings", return_value=["old"]), \
                patch.object(completion, "resolve_verified") as resolve:
            with self.assertRaisesRegex(Refused, "stop"):
                self.advance(metadata=metadata, measure=Mock(side_effect=Refused("stop")))
            resolve.assert_called_once()
            self.pull["unresolved"] = []
            invalid = Mock(return_value=dict(current=True, valid=False, validationReport="", evidence=dict(risk=dict(intermediate=intermediate))))
            with patch.object(completion, "metadata_finding", return_value=dict(next="correct-task-metadata")):
                self.assertEqual(self.advance(metadata=invalid, comment=Mock())["next"], "correct-task-metadata")
        self.state["tasks"]["7"].pop("securityReview")
        waiting = type("Pending", (ReviewChecksPending,), {"__init__": lambda self: setattr(self, "names", ["lint"])})()
        intermediate["verdict"] = "not required"
        with patch.object(completion, "prior_security_findings", return_value=[]):
            self.assertEqual(self.advance(metadata=metadata, measure=Mock(side_effect=waiting))["checks"], ["lint"])
            packet = dict(pull=dict(self.pull), task=self.source, metadata=dict(current=True, valid=True),
                          qaGate=dict(required=False), trunk=dict(required=False), exemptions=dict(required=False),
                          provenance=dict(exit=0))
            packet["pull"].update(unresolved=[], mergeable="MERGEABLE", reviewedHead=True)
            self.pull["unresolved"] = []
            statuses = iter(["In Progress", "In Progress", "In Progress"])
            with patch.object(completion, "pull_facts", return_value=1), patch.object(completion, "hosted_checks_failed", return_value=False), \
                    self.assertRaisesRegex(Refused, "Complete was not confirmed"):
                self.advance(metadata=metadata, measure=Mock(return_value=packet), current_status=Mock(side_effect=lambda *a: next(statuses)))
