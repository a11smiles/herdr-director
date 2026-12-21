"""Delivery-gate adjudication, stopped-coaching referral, overdue review races and the service polling guard."""
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from kit.runtime import adjudication as adj, alerts
from kit.runtime.dispatch import BudgetExhausted
from kit.runtime.journal import Conflict
from kit.runtime.plans import save_bytes
from kit.runtime.workflow import begin_task
from test_effects import MemoryStore


class RacingStore(MemoryStore):
    """A journal whose state changes between a read and the following append."""
    def __init__(self):
        super().__init__()
        self.conflicts = 0
        self.after_read = None

    def read(self):
        tip, state = super().read()
        if self.after_read:
            hook, self.after_read = self.after_read, None
            hook(self.state)
        return tip, state

    def append(self, base, state):
        if self.conflicts:
            self.conflicts -= 1
            raise Conflict()
        return super().append(base, state)


class GateFixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.cfg = dict(machine="m", project="r", witness=str(self.root / "head"), governorEvidence=str(self.root / "gov"))
        self.digest = save_bytes(self.root / "head.pr-evidence", b"Evidence: measured gate.")
        self.store = RacingStore()
        self.store.state["owner"] = dict(machine="m", terminal="t1")
        begin_task(self.store.state, 1, ["AC1"])

    def gate(self, **decision):
        base = dict(head="a" * 40, digest=self.digest, reason="outside scope", exhausted=[])
        self.store.state["tasks"]["1"].update(stage="adjudicate-delivery-gate", publication=dict(head="a" * 40),
                                              gateDecision=dict(base, **decision))

    def adjudicate(self, ruling=None, error=None):
        _, state = self.store.read()
        with patch.object(adj, "decide_case", side_effect=error, return_value=ruling) as decide:
            adj.adjudicate_gate(self.cfg, self.store, state, 1, Mock(), Mock())
        return decide


class GateForwardTests(GateFixture):
    """A gate that would end as a hold goes forward, once for each head, before it is ever held."""
    def spent(self):
        self.gate(exhausted=["qa"])
        _, state = self.store.read()
        with patch.object(adj, "decide_case") as decide, patch("builtins.print"):
            adj.adjudicate_gate(self.cfg, self.store, state, 1, Mock(), Mock(), repair=Mock(), clock=lambda: 1000)
        self.assertFalse(decide.called)
        return self.store.state["tasks"]["1"]

    def test_an_exhausted_gate_is_measured_again_then_corrected_once_then_held_for_that_head(self):
        task = self.spent()
        self.assertEqual((task["stage"], task["gateForward"]["step"]), ("verify-task-completion", "measured"))
        # it fails again on the same head: one correction turn carries the exact finding, every stage has a turn for it
        before = dict(task.get("ownerTurns", {}))
        self.gate(exhausted=["qa"])
        self.store.state["tasks"]["1"]["gateForward"] = task["gateForward"]
        task = self.spent_again()
        self.assertEqual((task["stage"], task["gateCorrection"], task["gateForward"]["step"]),
                         ("development", dict(head="a" * 40, digest=self.digest), "corrected"))
        self.assertEqual(task["ownerTurns"]["qa"], before.get("qa", 0) + 1)
        # both steps are taken for this head: only now is it held
        self.gate(exhausted=["qa"])
        self.store.state["tasks"]["1"]["gateForward"] = task["gateForward"]
        task = self.spent_again()
        self.assertEqual(task["stage"], "owner-decision")
        self.assertTrue(task["gateDecision"]["held"])

    def spent_again(self):
        _, state = self.store.read()
        with patch.object(adj, "decide_case"), patch("builtins.print"):
            adj.adjudicate_gate(self.cfg, self.store, state, 1, Mock(), Mock(), repair=Mock(), clock=lambda: 1000)
        return self.store.state["tasks"]["1"]

    def test_a_new_head_has_its_own_steps(self):
        self.gate(exhausted=["qa"])
        self.store.state["tasks"]["1"]["gateForward"] = dict(head="b" * 40, step="corrected", at=1)
        task = self.spent_again()
        self.assertEqual(task["gateForward"]["step"], "measured")


class GateAdjudicationTests(GateFixture):
    def test_each_route_is_taken_by_the_process_and_nobody_is_asked(self):
        remeasure = dict(route="implement", choice="remeasure-published-metadata")
        table = [
            ("an unchanged remeasurement is held by the process", dict(gate="metadata", reason="unchanged after remeasurement"),
             None, None, "owner-decision", False),
            ("a metadata finding is remeasured by the process, with no Governor case", dict(gate="metadata"), remeasure, None,
             "verify-task-completion", False),
            ("an unchanged remeasurement is measured once more when the process repaired the description",
             dict(gate="metadata", reason="unchanged after remeasurement", repaired="repaired"), None, None, "verify-task-completion", False),
            ("a retained hold goes forward: its gate is measured again on the head", {}, dict(route="implement", choice="retain-delivery-hold", closure="Hold it"),
             None, "verify-task-completion", True),
            ("a spent stage goes forward: its gate is measured again on the head", dict(exhausted=["qa"]), None, None, "verify-task-completion", False),
            ("a Governor that returns no ruling is asked again later", {}, dict(route="owner", reason="governor invocation failed"),
             None, "adjudicate-delivery-gate", True),
            ("an exhausted governor budget is asked again later", {}, None, BudgetExhausted("spent"), "adjudicate-delivery-gate", True),
            ("an awaited governor case changes nothing", {}, dict(route="await-evidence"), None, "adjudicate-delivery-gate", True),
        ]
        for name, decision, ruling, error, stage, governed in table:
            with self.subTest(name):
                self.store = RacingStore()
                self.store.state["owner"] = dict(machine="m", terminal="t1")
                begin_task(self.store.state, 1, ["AC1"])
                repair = Mock(return_value=decision.pop("repaired", True))
                self.gate(**decision)
                _, state = self.store.read()
                with patch.object(adj, "decide_case", side_effect=error, return_value=ruling) as decide, \
                        patch.object(adj, "queue_question") as asked, patch("builtins.print") as said:
                    adj.adjudicate_gate(self.cfg, self.store, state, 1, Mock(), Mock(), repair=repair, clock=lambda: 1000)
                task = self.store.state["tasks"]["1"]
                self.assertEqual((task["stage"], decide.called, asked.called), (stage, governed, False))
                self.assertEqual(self.store.state.get("questions", {}), {})
                if stage == "verify-task-completion" and "gateForward" not in task:
                    self.assertEqual(task["metadataRemeasured"], self.digest)
                    self.assertNotIn("gateDecision", task)
                    repair.assert_called_once()
                elif stage == "verify-task-completion":
                    self.assertEqual((task["gateForward"]["step"], "gateDecision" in task, task["gateFindings"]), ("measured", False, []))
                if stage == "owner-decision":
                    self.assertTrue(task["gateDecision"]["held"])
                    self.assertIn("That is the Governor's ruling: nobody else is asked" if "Governor kept" in task["gateDecision"]["held"]
                                  else "It is stopped for a Governor ruling", said.call_args.args[0])
                    self.assertTrue(alerts.gate_question_stale(self.store.state, dict(issue=1),
                                                               dict(action="delivery-gate/" + self.digest)))
                if ruling and ruling.get("reason") == "governor invocation failed":
                    self.assertEqual((task["gateDecision"]["cases"], task["gateDecision"]["caseAt"]), (1, 1000))

    def test_a_failed_governor_is_retried_in_new_cases_then_the_correction_goes_ahead(self):
        failed = dict(route="owner", reason="governor invocation failed")
        self.gate()
        seen = []
        now = [1000]
        for attempt in range(adj.GATE_CASES):
            _, state = self.store.read()
            with patch.object(adj, "decide_case", return_value=failed) as decide:
                adj.adjudicate_gate(self.cfg, self.store, state, 1, Mock(), Mock(), clock=lambda: now[0])
                _, state = self.store.read()
                if "gateDecision" in state["tasks"]["1"]:
                    adj.adjudicate_gate(self.cfg, self.store, state, 1, Mock(), Mock(), clock=lambda: now[0] + 1)
            self.assertEqual(decide.call_count, 1, "the next case waits")
            seen.append(decide.call_args.args[3]["measurement"])
            now[0] += adj.GATE_RETRY
        task = self.store.state["tasks"]["1"]
        self.assertEqual(len(set(seen)), adj.GATE_CASES)
        self.assertEqual((task["stage"], task["correction"], "gateDecision" in task), ("development", self.digest, False))
        self.assertEqual(self.store.state.get("questions", {}), {})
        with self.subTest("a gate an earlier release left with the owner is taken back by the process"):
            self.gate(gate="metadata", reason="requires correction outside architect assessment fields")
            self.store.state["tasks"]["1"]["stage"] = "owner-decision"
            self.assertTrue(adj.gate_owed(self.store.state["tasks"]["1"]))
            repair = Mock(return_value=False)
            _, state = self.store.read()
            adj.adjudicate_gate(self.cfg, self.store, state, 1, Mock(), Mock(), repair=repair)
            self.assertEqual(self.store.state["tasks"]["1"]["stage"], "owner-decision", "a repair that failed is tried again")
            adj.adjudicate_gate(self.cfg, self.store, state, 1, Mock(), Mock(), repair=Mock(return_value=True))
            self.assertEqual(self.store.state["tasks"]["1"]["stage"], "verify-task-completion")
            self.assertTrue(alerts.gate_question_stale(self.store.state, dict(issue=1), dict(action="delivery-gate/" + self.digest)))
            self.store.state["tasks"]["1"].update(stage="owner-decision", gateDecision=dict(
                gate="metadata", digest=self.digest, exhausted=[], reason="x", ownerAnswer="a"))
            self.assertFalse(adj.gate_owed(self.store.state["tasks"]["1"]))
            self.store.state["tasks"]["1"]["gateDecision"] = dict(digest=self.digest, exhausted=["qa"], reason="stage limit", held="x")
            self.assertFalse(adj.gate_owed(self.store.state["tasks"]["1"]))
        with self.subTest("the pass takes such a gate back and its failure holds up nothing else"):
            self.gate(gate="metadata")
            self.store.state["tasks"]["1"]["stage"] = "owner-decision"
            with patch.object(adj, "forward_owner_routes"), patch.object(adj, "rule_disputes"), patch("builtins.print") as said, \
                    patch.object(adj, "adjudicate_gate", side_effect=OSError("offline")) as gate:
                adj.adjudicate_one(self.cfg, self.store, Mock(), Mock())
            self.assertEqual(gate.call_args.args[3], 1)
            self.assertRegex(said.call_args.args[0], r"^Task #1 delivery gate pending: OSError at adjudication\.py:\d+ in \w+: offline$")

    def test_the_published_description_is_repaired_before_remeasurement_and_a_failed_repair_is_tried_again(self):
        task = dict(publication=dict(pr=12))
        self.assertTrue(adj.repair_published(self.cfg, task), "no checkout: nothing to repair")
        cfg = dict(self.cfg, worktree="w")
        with patch("kit.runtime.config.project_binding", return_value=dict(slug="o/r")), patch("builtins.print") as said, \
                patch("kit.runtime.task_publication.repair_description", return_value=True) as repair:
            self.assertEqual(adj.repair_published(cfg, task), "repaired")
            self.assertEqual(repair.call_args.args, (dict(slug="o/r"), 12))
            repair.return_value = False
            self.assertIs(adj.repair_published(cfg, task), True)
            repair.return_value = True
            adj.repair_published(cfg, task)
            self.assertIn("PR #12 description repaired", said.call_args.args[0])
            repair.side_effect = OSError("offline")
            self.assertFalse(adj.repair_published(cfg, task))
            self.assertIn("description repair pending: OSError", said.call_args.args[0])

    def test_owner_directions_join_the_evidence_and_races_stop_or_retry_the_write(self):
        scope = dict(issue=1, action="delivery-gate/" + self.digest)
        ident = save_bytes(self.root / "head.directions", json.dumps(dict(
            project="r", scope=scope, supersedes=None, effect=None, topic=None, text="Hold for review.")).encode())
        self.store.state["directions"] = {ident: dict(id=ident, order=1, supersedes=None, scope=scope)}
        self.gate()
        _, state = self.store.read()
        with patch.object(adj, "decide_case", return_value=dict(route="await-evidence")) as decide:
            adj.adjudicate_gate(self.cfg, self.store, state, 1, Mock(), Mock())
        self.assertIn("ownerDirections", decide.call_args.args[3]["evidence"])
        self.gate(exhausted=["qa"])
        self.store.after_read = lambda live: live["owner"].update(machine="other")
        _, state = self.store.read()
        with patch("builtins.print"):
            adj.adjudicate_gate(self.cfg, self.store, state, 1, Mock(), Mock())
            self.assertEqual(self.store.state["tasks"]["1"]["stage"], "adjudicate-delivery-gate")
            self.store.state["owner"]["machine"] = "m"
            self.store.conflicts = 1
            _, state = self.store.read()
            adj.adjudicate_gate(self.cfg, self.store, state, 1, Mock(), Mock())
            self.assertEqual(self.store.state["tasks"]["1"]["stage"], "verify-task-completion", "a raced write is retried and goes forward")
            self.gate(exhausted=["qa"])
            self.store.conflicts = 9
            _, state = self.store.read()
            with self.assertRaisesRegex(Conflict, "needs reconciliation"):
                adj.adjudicate_gate(self.cfg, self.store, state, 1, Mock(), Mock())


class CoachingReferralTests(GateFixture):
    def setUp(self):
        super().setUp()
        self.evidence = dict(slot="s1", head="h" * 40, findings=[dict(path="outside.py")])
        digest = save_bytes(self.root / "head.coaching-evidence", json.dumps(self.evidence).encode())
        self.store.state["jobs"] = {"s1": dict(job="coaching", state="adjudicate-coaching", stopEvidence=digest,
                                               published=dict(head="h" * 40), publishedFiles=["inside.py"])}

    def refer(self):
        _, state = self.store.read()
        return adj.refer_stopped_coaching(self.cfg, self.store, state, "s1")

    def test_a_verified_scope_conflict_or_exhausted_stage_is_referred_to_the_owner_once(self):
        self.refer()
        job = self.store.state["jobs"]["s1"]
        self.assertEqual(job["state"], "owner-decision")
        self.assertIn(job["question"], self.store.state["questions"])
        for label, change in (("slot", lambda e: e.update(slot="other")), ("head", lambda e: e.update(head="x")),
                              ("scope", lambda e: e.update(findings=[dict(path="inside.py")]))):
            with self.subTest(label):
                self.store.state["jobs"]["s1"]["stopEvidence"] = save_bytes(
                    self.root / "head.coaching-evidence", json.dumps(dict(self.evidence, **{})).encode())
                evidence = dict(self.evidence)
                change(evidence)
                self.store.state["jobs"]["s1"]["stopEvidence"] = save_bytes(
                    self.root / "head.coaching-evidence", json.dumps(evidence).encode())
                with self.assertRaisesRegex(ValueError, "exhausted stage or a verified scope conflict"):
                    self.refer()
        self.store.state["stages"]["s1/qa"] = ["r"] * 5
        self.store.state["jobs"]["s1"]["stopEvidence"] = save_bytes(
            self.root / "head.coaching-evidence", json.dumps(dict(self.evidence, slot="other")).encode())
        self.refer()

    def test_a_changed_job_stops_the_referral_and_a_busy_journal_is_retried_then_reported(self):
        self.store.after_read = None
        original = self.store.read
        calls = []
        def changing():
            calls.append(1)
            if len(calls) == 3:
                self.store.state["jobs"]["s1"]["state"] = "reassigned"
            return original()
        with patch.object(self.store, "read", side_effect=changing):
            self.refer()
        self.assertEqual(self.store.state["jobs"]["s1"]["state"], "reassigned")
        self.assertNotIn("question", self.store.state["jobs"]["s1"])
        self.store.state["jobs"]["s1"]["state"] = "adjudicate-coaching"
        self.store.conflicts = 9
        with self.assertRaisesRegex(Conflict, "changed during handoff"):
            self.refer()


class OverdueAndPollingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.cfg = dict(machine="m", project="r", witness=str(self.root / "head"), governorScratch=str(self.root),
                        governorSigningKey=b"k")
        self.store = RacingStore()
        self.store.state["owner"] = dict(machine="m", terminal="t1")
        begin_task(self.store.state, 4, ["AC1"])
        self.store.state.update(
            reviewAssignments={"rc": dict(issue=4, stage="plan", due=1, finding=True, candidate="c1")},
            actions={"rc": dict(id="rc")}, stages={"4/plan": ["rc"]})
        self.store.state["tasks"]["4"].update(stage="owner-decision")

    def overdue(self):
        with patch.object(adj, "current_assignment", return_value=True), \
                patch("kit.runtime.worker_receipts.load_review", return_value=dict(result="rejected")):
            return adj.overdue_review(self.cfg, self.store, "rc", clock=lambda: 5)

    def test_overdue_review_stops_on_a_changed_owner_or_recorded_fallback_and_retries_a_busy_journal(self):
        rows = lambda: self.store.state["reviewAssignments"]["rc"]
        rows()["delivery"] = dict(state="sent", at=1)
        self.assertIsNone(self.overdue())
        # the unanswered assignment goes back to the Director on the same cadence, and nobody is asked
        self.assertEqual((rows().get("delivery"), rows()["due"], rows()["redeliveries"]), (None, 1805, 1))
        self.assertEqual(self.store.state.get("questions", {}), {})
        tip = self.store.tip
        self.overdue()
        self.assertEqual(self.store.tip, tip)
        for change in (dict(answer="a"), dict()):
            rows().update(due=1, **change)
            self.store.state["owner"] = dict(machine="m" if change else "other", terminal="t1")
            self.overdue()
            self.assertEqual(self.store.tip, tip)
            rows().pop("answer", None)
        self.store.state["owner"] = dict(machine="m", terminal="t1")
        self.store.conflicts = 9
        with self.assertRaisesRegex(Conflict, "awaits journal reconciliation"):
            self.overdue()

    def test_service_polls_only_when_keyed_idle_and_reports_a_failed_pass_without_stopping(self):
        service = adj.ReviewService(dict(self.cfg), self.store, None, lambda: True)
        self.addCleanup(service.close)
        service.cfg.pop("governorSigningKey")
        with patch.object(service, "run") as run:
            service.poll()
            service.cfg["governorSigningKey"] = b"k"
            service.next_at = time.monotonic() + 100
            service.poll()
            service.next_at = 0
            service.poll()
            service.future.result(timeout=5)
            run.assert_called_once_with()
            service.next_at = 0
            service.future = Mock(done=Mock(return_value=False))
            service.poll()
            run.assert_called_once_with()
            service.future = Mock(done=Mock(return_value=True), result=Mock(side_effect=RuntimeError("boom")))
            with patch("sys.stderr") as err:
                service.poll()
            service.future.result(timeout=5) if hasattr(service.future, "result") else None
        self.assertIn("Review adjudication pending", "".join(c.args[0] for c in err.write.call_args_list))

    def test_service_evaluates_cases_in_a_private_scratch_directory_through_the_governor(self):
        service = adj.ReviewService(dict(self.cfg), self.store, "auth", lambda: True)
        self.addCleanup(service.close)
        seen = {}
        def adjudicate(cfg, store, authority, evaluate):
            seen["result"] = evaluate("case")
        self.store.state["reviewAssignments"] = {}
        with patch.multiple(adj, handle_choices=Mock(), deliver_branches=Mock(), adjudicate_one=adjudicate,
                            invoke=Mock(side_effect=lambda case, scratch, *a, **k: (case, Path(scratch).is_dir()))):
            service.run()
        self.assertEqual(seen["result"], ("case", True))
