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
from kit.runtime.task_completion import (check_validation, complete_task, failed_completion_gates, premise_gap, read_pull,
                                         task_status, tracker_gap, handoff_unchanged, qa_ledger_stale, signed_qa_report,
                                         write_qa,
                                         confirm_status_reply, fetch_verified_head, run_status_writer)


from launched import past_interpreter  # noqa: E402


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.head = "a" * 40
        self.pull = dict(checkRollup="SUCCESS", pendingChecks=[], unresolved=[], mergeable="MERGEABLE")
        self.report = dict(issue=7, trackerStatus="In Progress", validation="unknown", checksVerified=False)

    def test_a_missing_board_status_or_journaled_pull_request_names_its_reason(self):
        publication = dict(pr=77, head=self.head)
        self.assertIsNone(tracker_gap(self.report, 7, "In Progress", publication))
        for reason, board, published in (("tracker status unavailable", None, publication),
                                         ("tracker status unavailable", "", publication),
                                         ("no journaled task pull request", "In Progress", {}),
                                         ("no journaled task pull request", "In Progress", dict(pr=77)),
                                         ("no journaled task pull request", "In Progress", dict(head=self.head))):
            with self.subTest(reason, board=board, published=published):
                gap = tracker_gap(self.report, 7, board, published)
                self.assertEqual((gap["reason"], gap["owner"], gap["validation"]), (reason, "director", "unknown"))

    def test_an_unreadable_or_moved_pull_request_names_its_reason_and_a_readable_one_is_returned(self):
        def broken(error):
            def raiser(*a):
                raise error
            return raiser
        inspect = Mock(return_value=self.pull)
        self.assertEqual(read_pull({}, self.report, 7, 77, self.head, inspect), (self.pull, None))
        inspect.assert_called_once_with({}, 77, self.head)
        for reason, error in (("published head changed", ReviewTargetChanged("moved")),
                              ("pull request evidence unavailable", Refused("no")),
                              ("pull request evidence unavailable", OSError()),
                              ("pull request evidence unavailable", ValueError()),
                              ("pull request evidence unavailable", subprocess.SubprocessError())):
            with self.subTest(reason, error=type(error).__name__):
                pull, gap = read_pull({}, self.report, 7, 77, self.head, broken(error))
                self.assertEqual((pull, gap["reason"], gap["owner"]), (None, reason, "director"))

    def test_check_validation_reports_failed_pending_unavailable_and_billing_verified_checks(self):
        def validate(**change):
            report = dict(self.report)
            outcome = check_validation(report, dict(self.pull, **change), 77, self.head)
            return outcome, report
        with patch.object(completion, "hosted_checks_failed", side_effect=lambda pull: pull.get("failed", False)):
            outcome, report = validate()
            self.assertEqual((outcome, report["checkRollup"], report["unresolvedThreads"]), (None, "SUCCESS", 0))
            self.assertEqual(validate(failed=True)[0]["validation"], "failed")
            for change in (dict(pendingChecks=["lint"]), dict(checkRollup="PENDING"), dict(checkRollup="EXPECTED")):
                with self.subTest(change=change):
                    self.assertEqual(validate(**change)[0]["validation"], "pending")
            self.assertEqual(validate(checkRollup="FAILURE")[0]["reason"], "final-head checks unavailable")
            outcome, report = validate(checkRollup="FAILURE", verifiedBillingChecks=["billing"])
            self.assertEqual((outcome, report["verifiedBillingChecks"]), (None, ["billing"]))
            self.assertEqual(validate(unresolved=[1, 2])[1]["unresolvedThreads"], 2)

    def test_a_completion_premise_without_evidence_at_the_head_blocks_completion(self):
        premise = dict(status="open", owner="analyst", verification="Answer it.", head=self.head)
        blocked = premise_gap(dict(self.report), dict(p=premise), self.head)
        self.assertEqual((blocked["reason"], blocked["owner"], blocked["verification"]),
                         ("completion premise lacks evidence at the published head", "analyst", "Answer it."))
        self.assertEqual(premise_gap(dict(self.report), dict(p=dict(premise, status="verified", head="b" * 40)), self.head)["owner"], "analyst")
        report = dict(self.report)
        self.assertIsNone(premise_gap(report, dict(p=dict(premise, status="verified")), self.head))
        self.assertEqual(list(report["premises"]), ["p"])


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
                self.assertEqual(past_interpreter(run.call_args.args[0])[1:3], ["apply-qa", "7"])

    def test_the_status_writer_runs_at_the_reviewed_head_and_must_echo_the_new_status(self):
        head = "a" * 40
        with tempfile.TemporaryDirectory() as tmp:
            calls = []
            def git(root, *args):
                calls.append(args)
                return head if args[0] == "rev-parse" else ""
            def run(reply):
                return patch.object(completion.subprocess, "run", return_value=reply)
            with patch.object(completion, "git", git):
                fetch_verified_head(tmp, 77, head)
                self.assertEqual(calls, [("fetch", "--no-tags", "origin", "refs/pull/77/head"), ("rev-parse", "FETCH_HEAD^{commit}")])
                with patch.object(completion, "git", lambda root, *a: "b" * 40), \
                        self.assertRaisesRegex(Refused, "head changed before running"):
                    fetch_verified_head(tmp, 77, head)
                calls.clear()
                fence = Mock()
                with run(Mock(returncode=0, stdout=b"#7 Status: Complete\n")) as writer:
                    reply = run_status_writer(Path(tmp), "/bin/writer", 7, "Complete", head, fence)
                fence.assert_called_once()
                self.assertEqual([c[0] for c in calls], ["worktree", "worktree"])
                self.assertEqual((calls[0][1], calls[1][1]), ("add", "remove"))
                self.assertEqual(writer.call_args.args[0], ["/bin/writer", "7", "Complete"])
                self.assertEqual(writer.call_args.kwargs["env"]["PROCESS_PROJECT_ROOT"], tmp)
                confirm_status_reply(reply, 7, "Complete")
                calls.clear()
                failing = Mock(side_effect=OSError("fenced"))
                with run(reply), self.assertRaisesRegex(OSError, "fenced"):
                    run_status_writer(Path(tmp), "/bin/writer", 7, "Complete", head, failing)
                self.assertEqual(calls[-1][1], "remove")

    def test_the_status_reply_must_echo_the_issue_and_status_with_a_zero_exit(self):
        for label, reply, ok in (("echoed", Mock(returncode=0, stdout=b"noise\n#7 Status: Complete\n"), True),
                                 ("nothing", Mock(returncode=0, stdout=b"nothing\n"), False),
                                 ("another issue", Mock(returncode=0, stdout=b"#8 Status: Complete\n"), False),
                                 ("another status", Mock(returncode=0, stdout=b"#7 Status: Done\n"), False),
                                 ("failed exit", Mock(returncode=4, stdout=b"#7 Status: Complete\n"), False)):
            with self.subTest(label):
                if ok:
                    confirm_status_reply(reply, 7, "Complete")
                else:
                    with self.assertRaisesRegex(Refused, rf"needs readback \(exit {reply.returncode}\)"):
                        confirm_status_reply(reply, 7, "Complete")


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

    def test_a_report_for_another_head_plan_or_stage_is_refused_and_a_changed_pull_is_not_the_handoff(self):
        task = self.state["tasks"]["7"]
        signed, raw, qa = signed_qa_report(self.state, 7, task, self.storage, self.head)
        self.assertEqual((signed["stage"], qa["report"], json.loads(raw)), ("qa", "Passed", self.qa))
        for label, change in (("stage", lambda: self.state["actions"]["r"].update(stage="review")),
                              ("disposition", lambda: self.state["actions"]["r"].update(disposition="revision-required")),
                              ("plan", lambda: task.update(approvedPlan="other")),
                              ("head", lambda: task["publication"].update(head="b" * 40))):
            with self.subTest(label):
                saved = (dict(self.state["actions"]["r"]), dict(task), dict(task["publication"]))
                change()
                with self.assertRaisesRegex(Refused, "requires the QA report"):
                    signed_qa_report(self.state, 7, task, self.storage, task["publication"]["head"] if label == "head" else self.head)
                self.state["actions"]["r"].update(saved[0])
                task.update(saved[1])
                task["publication"].update(saved[2])
        with self.assertRaisesRegex(Refused, "requires the QA report"):
            signed_qa_report(self.state, 8, task, self.storage, self.head)
        self.assertTrue(handoff_unchanged(self.pull, self.binding, qa))
        for change in (dict(body="other"), dict(state="CLOSED"), dict(base="dev")):
            with self.subTest(change):
                self.assertFalse(handoff_unchanged(dict(self.pull, **change), self.binding, qa))

    def test_the_qa_ledger_is_stale_for_criterion_problems_or_evidence_other_than_the_signed_row(self):
        qa = dict(criteria=[dict(criterion="Met", evidence=" ok ")])
        fresh = dict(criteria=[dict(number=1, text="Met")], criterionProblems=[], qaRecords={"1": dict(evidence=self.head + " ok")})
        self.assertFalse(qa_ledger_stale(fresh, qa, self.head))
        for label, change in (("problems", dict(criterionProblems=["x"])), ("no record", dict(qaRecords={})),
                              ("another head", dict(qaRecords={"1": dict(evidence="b" * 40 + " ok")})),
                              ("other evidence", dict(qaRecords={"1": dict(evidence=self.head + " no")}))):
            with self.subTest(label):
                self.assertTrue(qa_ledger_stale(dict(fresh, **change), qa, self.head))

    def test_a_foreign_status_or_criteria_pending_checks_and_a_changed_pull_stop_before_any_status_write(self):
        self.assertEqual(self.advance(current_status=Mock(return_value="Blocked")),
                         dict(next="reconcile-task-status", head=self.head, status="Blocked"))
        self.source["criteria"][0]["text"] = "Different"
        self.assertEqual(self.advance()["next"], "reconcile-task-criteria")
        self.source["criteria"][0]["text"] = "Met"
        self.pull.update(body="other")
        with self.assertRaisesRegex(Refused, "changed after the architect handoff"):
            self.advance()
        self.pull.update(body="Passed")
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
