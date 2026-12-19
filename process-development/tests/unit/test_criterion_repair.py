import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import json
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from kit.runtime.authority import canonical
from kit.runtime.dispatch import Refused
from kit.runtime.review_repair import delegate_criterion_repair
from test_effects import MemoryStore


class RepairFixture(unittest.TestCase):

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.head = "a" * 40
        self.store = MemoryStore()
        self.store.state["owner"] = dict(machine="m", terminal="director")
        self.gate = dict(approved=True, files=["src/a.py"], plan="plan-digest")
        self.store.state["migrationInventory"] = {"7": dict(pr=8, head=self.head, planGate=self.gate)}
        self.verdict = dict(id="verdict", issue=7, stage="delivery-review", assessment="rep", evidence="pkt",
                            criteria=["one"], epoch=1, status="settled", disposition="revision-required")
        self.store.state["actions"]["verdict"] = self.verdict
        self.report = dict(failed=["one"])
        self.packet = dict(task=dict(criteria=[dict(text="one")]))
        self.pulls = [dict(pr=8, head=self.head, state="OPEN")]
        self.enabled = True
        self.sent = []
        self.channel = SimpleNamespace(
            store=self.store, enabled=lambda: self.enabled, broker=SimpleNamespace(capacity=lambda: (3, set())),
            cfg=dict(machine="m", worktree=str(self.root), witness=str(self.root / "head"),
                     targets={"development": dict(harness="codex", role="developer"), "qa": dict(role="qa")}))
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        for target, kwargs in {
                "kit.runtime.config.project_binding": dict(return_value=dict(root=str(self.root))),
                "kit.runtime.review_repair.read_plan": dict(side_effect=lambda _, digest: json.dumps(
                    self.report if digest == "rep" else self.packet).encode()),
                "kit.runtime.review_repair.linked_pull_inventory": dict(side_effect=lambda *_: dict(pulls=self.pulls)),
                "kit.runtime.delivery_review.verify_assessment": {},
                "kit.runtime.issue_team.rejected_criterion": dict(side_effect=lambda *_: self.verdict),
                "kit.runtime.scope_intake.delivery_lane": dict(return_value="lane-x"),
                "kit.runtime.review_repair.verified_repair_source": dict(return_value=dict(root="r")),
                "kit.runtime.harness.launch_argv": dict(side_effect=lambda *a: ["run", a[2]]),
                "kit.runtime.reviewer_launch.send_reviewer": dict(side_effect=lambda *a, **k: self.sent.append((a, k)) or "t1")}.items():
            self.stack.enter_context(patch(target, **kwargs))


class DeliveryCorrectionTests(RepairFixture):
    def test_delivery_rejection_assigns_the_developer_the_failed_criteria_and_approved_files_only(self):
        action = delegate_criterion_repair(self.channel, 7, self.verdict)
        self.assertEqual((action["deliveryRejection"], action["repairPr"], action["inputHead"], action["criteria"],
                          action["approvedRepairFiles"], action["deliveryLane"]),
                         ("verdict", 8, self.head, ["one"], ["src/a.py"], "lane-x"))
        (args, kwargs), = self.sent
        packet = json.loads(args[7]["packet.json"])
        self.assertEqual((packet["files"], packet["plan"], packet["deliveryReview"]), (["src/a.py"], "plan-digest", self.report))
        self.assertTrue(kwargs["writable"])
        self.assertIn("Include exactly one Lane: lane-x", args[6][1])

    def test_a_moved_pr_head_unapproved_plan_or_lost_project_owner_refuses_before_any_developer_is_launched(self):
        self.pulls = [dict(pr=8, head="b" * 40, state="OPEN")]
        with self.assertRaisesRegex(Refused, "rejected PR head"):
            delegate_criterion_repair(self.channel, 7, self.verdict)
        self.pulls = [dict(pr=8, head=self.head, state="OPEN")]
        self.store.state["migrationInventory"]["7"]["planGate"] = {}
        with patch("kit.runtime.migration.inspect_plan_records", return_value=[]) as inspect, \
             patch("kit.runtime.pull_review.task_evidence", return_value=dict(base="c" * 40)), \
             patch("kit.runtime.migration.existing_plan_gate", return_value=dict(approved=False)) as gate, \
             self.assertRaisesRegex(Refused, "approved plan's file scope"):
            delegate_criterion_repair(self.channel, 7, self.verdict)
        inspect.assert_called_once()
        self.assertEqual(gate.call_args.args[2]["delivery"], dict(base="c" * 40))
        self.assertEqual(self.sent, [])
        self.pulls = [dict(pr=8, head=self.head, state="OPEN")]
        self.store.state["migrationInventory"]["7"]["planGate"] = self.gate
        self.enabled = False
        with self.assertRaisesRegex(Refused, "lost its owning issue"):
            delegate_criterion_repair(self.channel, 7, self.verdict)
        self.assertEqual(self.sent, [])


class NativeAndQaCorrectionTests(RepairFixture):
    def setUp(self):
        super().setUp()
        self.publication = dict(base="c" * 40, head=self.head)
        self.verdict.update(stage="native-review", ordinal=1, adoptedConformance=self.publication)
        self.packet = dict(publication=self.publication)
        for target, kwargs in {
                "kit.runtime.native_review_worker.verify_verdict": {},
                "kit.runtime.pull_review.task_evidence": dict(return_value=dict(base="c" * 40, criteria=[dict(text="one")]))}.items():
            self.stack.enter_context(patch(target, **kwargs))

    def test_conformance_and_qa_corrections_are_assigned_stopped_or_refused_by_review_state(self):
        def fifth():
            self.verdict["ordinal"] = 5
            decision = delegate_criterion_repair(self.channel, 7, self.verdict)
            self.assertEqual((decision["next"], decision["stage"], decision["receipt"]), ("route-owner-decision", "conformance", "verdict"))
            self.verdict["ordinal"] = 1
            self.packet = dict(publication=dict(self.publication, base="d" * 40))
            with self.assertRaisesRegex(Refused, "measured publication and base"):
                delegate_criterion_repair(self.channel, 7, self.verdict)
            self.assertEqual(self.sent, [])

        def assigned():
            action = delegate_criterion_repair(self.channel, 7, self.verdict)
            self.assertEqual((action["conformanceRejection"], action["criteria"]), ("verdict", ["one"]))
            self.assertIn("conformance", json.loads(self.sent[0][0][7]["packet.json"]))

        def qa():
            self.verdict.update(stage="qa")
            with patch("kit.runtime.reviewer_launch.verify_existing_qa", return_value="recheck"):
                decision = delegate_criterion_repair(self.channel, 7, self.verdict)
                self.assertEqual((decision["next"], decision["role"], decision["head"]), ("dispatch-role", "qa", self.head))
                self.assertEqual(self.store.state["actions"]["verdict"]["qaFollowup"], "recheck")
                self.store.state["actions"]["verdict"] = dict(self.verdict, disposition="changed")
                with self.assertRaisesRegex(Refused, "QA recheck lost"):
                    delegate_criterion_repair(self.channel, 7, self.verdict)
            with patch("kit.runtime.reviewer_launch.verify_existing_qa", return_value="repair"):
                self.store.state["actions"]["verdict"] = self.verdict
                self.verdict["criteria"] = ["q1"]
                action = delegate_criterion_repair(self.channel, 7, self.verdict)
            self.assertEqual(action["criteria"], ["q1"])

        for scenario in (fifth, assigned, qa):
            with self.subTest(scenario.__name__):
                self.setUp()
                scenario()
