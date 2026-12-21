import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from kit.runtime import analyst, worker_receipts
from kit.runtime.dispatch import acknowledge, record_launch, reserve
from kit.runtime.monitor import observe_missing_verdict
from kit.runtime.scope_intake import needs_qa_dispatch
from kit.runtime.worker_receipts import ReceiptCollector, SettlementRefused, action_area, return_settlement
from test_effects import MemoryStore


class ExistingPullAdmissionTests(unittest.TestCase):
    def test_a_registered_pull_request_resumes_without_a_requirement_review(self):
        from kit.runtime.admission import LaunchHeld
        store = MemoryStore()
        store.state.update(project="o/r", owner=dict(machine="m"), migrationInventory={"7": dict(next="resume-existing-pr", pr=4)})
        binding = dict(slug="o/r", root=".", project=dict(tracker=dict(requirementCoverage=True)))
        review = Mock()
        ready = Mock(return_value=dict(ready=True, size=dict(requirement=2), gaps=[]))
        def admit():
            return analyst.require_task_review(dict(machine="m"), store, binding, 7, lambda: True, None, ready=ready, review=review)
        self.assertEqual(admit()["next"], "existing-pr-ready")
        ready.return_value = dict(ready=False, gaps=[dict(issue=2, reason="Requirement sizing failed (11 Tasks; other iteration [9])")])
        self.assertEqual(admit()["next"], "existing-pr-ready")
        # A Question asked after the work started never holds the started Task back.
        asked = [dict(issue=7, reason="Condition 2 failed: open Questions: #9."), dict(issue=2, reason="open question dependency #9")]
        ready.return_value = dict(ready=False, size=None, gaps=asked)
        self.assertEqual(admit()["next"], "existing-pr-ready")
        store.state.update(migrationInventory={}, tasks={"7": dict(stage="completion")})
        self.assertEqual(admit()["next"], "bug-task-ready")
        store.state.update(tasks={})
        with self.assertRaisesRegex(LaunchHeld, "correct-task-readiness .*open Questions: #9"):
            admit()
        store.state.update(migrationInventory={"7": dict(next="resume-existing-pr", pr=4)})
        review.assert_not_called()
        ready.return_value = dict(ready=False, gaps=[dict(issue=7, reason="no lane"), dict(issue=2, reason="open blocker dependency")])
        with self.assertRaisesRegex(LaunchHeld, "correct-task-readiness .*no lane.*open blocker"):
            admit()


class AbsentQaWorkerTests(unittest.TestCase):
    def test_an_acknowledged_adopted_qa_turn_whose_terminal_is_gone_is_closed_and_replaced(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = dict(machine="m", project="r", worktree=tmp, checkoutRoot=tmp, witness=str(Path(tmp)/"head"))
            store = MemoryStore()
            store.state["owner"] = dict(machine="m", terminal="director")
            store.state["migrationInventory"] = {"7": dict(next="resume-existing-pr", pr=4, head="b"*40,
                                                           delivery=dict(checks="SUCCESS", qaWithoutExactHead=[1]))}
            row = reserve(store.state, 7, "qa", "existing-pr-qa/one", 1, existing_qa="b"*40)
            receipt = row["id"]
            row.update(existingPr=4, inputHead="b"*40)
            store.state["workerLaunchParents"] = {receipt: "t9"}
            record_launch(store.state, receipt, 1, "worker")
            area = action_area(cfg, receipt)
            (area/"grant").mkdir(parents=True)
            (area/"outbox").mkdir()
            (area/"grant/key").write_text("k")
            read = Mock(return_value=None)
            def tick():
                return observe_missing_verdict(cfg, store, receipt, lambda: True, read=read, clock=lambda: 100)
            tick()
            self.assertEqual(store.state["actions"][receipt]["status"], "launched")
            acknowledge(store.state, receipt, 1, "worker")
            self.assertFalse(needs_qa_dispatch(store.state, 7, store.state["migrationInventory"]["7"]))
            (area/"outbox/settle.json").touch()
            tick()
            self.assertEqual(store.state["actions"][receipt]["status"], "acknowledged")
            (area/"outbox/settle.json").unlink()
            tick()
            closed = store.state["actions"][receipt]
            self.assertEqual((closed["status"], closed["disposition"], closed["missingVerdict"]["absent"]),
                             ("settled", "interrupted", True))
            self.assertFalse((area/"grant/key").exists())
            self.assertNotIn(receipt, store.state.get("reviewAssignments", {}))
            self.assertTrue(needs_qa_dispatch(store.state, 7, store.state["migrationInventory"]["7"]))
            again = reserve(store.state, 7, "qa", "existing-pr-qa/one/after/"+receipt, 1, existing_qa="b"*40)
            self.assertEqual((again["status"], again["ordinal"]), ("reserved", 2))


class RefusedSettlementTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        tmp = self.tmp.name
        self.cfg = dict(machine="m", project="r", worktree=tmp, checkoutRoot=tmp, witness=str(Path(tmp)/"head"))
        self.store = MemoryStore()
        self.store.state["owner"] = dict(machine="m", terminal="director")

    def worker(self, stage):
        row = reserve(self.store.state, 7, stage, "one", 1, verified_delivery_head=stage == "requirement-review")
        receipt = row["id"]
        self.store.state["workerLaunchParents"] = {receipt: "t9"}
        record_launch(self.store.state, receipt, 1, "worker")
        acknowledge(self.store.state, receipt, 1, "worker")
        area = action_area(self.cfg, receipt)
        (area/"grant").mkdir(parents=True)
        (area/"outbox").mkdir()
        (area/"grant/key").write_text("k")
        packet = dict(request=dict(operation="settle", cause=receipt, assessment="a"*64), signature="s")
        (area/"outbox/settle.json").write_text(json.dumps(packet))
        return receipt, area

    def test_a_live_worker_is_told_why_and_can_settle_again(self):
        receipt, area = self.worker("requirement-review")
        send = Mock()
        observe = Mock(return_value=dict(address="worker", state="live"))
        return_settlement(self.cfg, self.store, area, receipt, "prerequisite evidence\nmust match", send=send, observe=observe)
        self.assertFalse((area/"outbox/settle.json").exists())
        self.assertEqual(len(list((area/"outbox").glob("refused-settle-*.json"))), 1)
        refusal = json.loads((area/"grant/settle-refused.json").read_text())
        self.assertEqual((refusal["receipt"], refusal["assessment"], refusal["reason"]),
                         (receipt, "a"*64, "prerequisite evidence\nmust match"))
        terminal, text = send.call_args.args
        self.assertEqual(terminal, "worker")
        self.assertIn("prerequisite evidence must match", text)
        self.assertEqual(self.store.state["actions"][receipt]["status"], "acknowledged")
        self.assertTrue((area/"grant/key").exists())
        return_settlement(self.cfg, self.store, area, receipt, "again", send=send, observe=observe)
        self.assertEqual(send.call_count, 1)

    def test_a_finished_requirement_reviewer_is_closed_so_a_fresh_review_is_assigned(self):
        for observation in (None, dict(address="worker", state="finished")):
            with self.subTest(observation=observation):
                self.setUp()
                receipt, area = self.worker("requirement-review")
                send = Mock()
                return_settlement(self.cfg, self.store, area, receipt, "stale", send=send, observe=Mock(return_value=observation))
                send.assert_not_called()
                closed = self.store.state["actions"][receipt]
                self.assertEqual((closed["status"], closed["disposition"]), ("settled", "not-delivered"))
                self.assertFalse((area/"grant/key").exists())

    def test_other_stages_keep_their_own_missing_verdict_recovery(self):
        receipt, area = self.worker("conformance")
        return_settlement(self.cfg, self.store, area, receipt, "bad", send=Mock(), observe=Mock(return_value=None))
        self.assertEqual(self.store.state["actions"][receipt]["status"], "acknowledged")
        self.assertFalse((area/"outbox/settle.json").exists())

    def test_the_collector_returns_a_refused_settlement_and_keeps_serving(self):
        receipt, area = self.worker("requirement-review")
        collector = ReceiptCollector(self.cfg, self.store, clock=lambda: 10)
        collector.project_prefix = ""
        area.rename(Path(self.tmp.name)/receipt)
        with patch.object(worker_receipts, "receive", side_effect=SettlementRefused("no")), \
                patch.object(worker_receipts, "return_settlement") as back:
            collector.poll()
        self.assertEqual(back.call_args.args[3:], (receipt, "no"))
        self.assertEqual(collector.retry_after[receipt], 40)

    def test_only_validation_refusals_are_returned(self):
        with patch.object(worker_receipts, "assess_report", side_effect=worker_receipts.Refused("bad quote")):
            with self.assertRaisesRegex(SettlementRefused, "bad quote"):
                worker_receipts.checked_assessment({}, None, {}, {}, "d", "approved")
        with patch.object(worker_receipts, "assess_report", side_effect=OSError("disk")):
            with self.assertRaises(OSError):
                worker_receipts.checked_assessment({}, None, {}, {}, "d", "approved")
        # a field of the wrong type or shape is the worker's to correct: it is told, never retried unanswered
        for error in (TypeError("unhashable type: 'list'"), AttributeError("int has no strip"), KeyError("criterion")):
            with patch.object(worker_receipts, "assess_report", side_effect=error):
                with self.assertRaisesRegex(SettlementRefused, "missing or of the wrong type"):
                    worker_receipts.checked_assessment({}, None, {}, {}, "d", "approved")


if __name__ == "__main__":
    unittest.main()
