"""Director start recovery: handoff delivery, queue continuation and the first action's refusal and hold routes."""
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from kit.runtime import bootstrap
from kit.runtime.admission import LaunchHeld
from kit.runtime.bootstrap import (continue_queue, deliver_handoff, dispatch_start_group, finish_handoff, first_action,
                                   record)
from kit.runtime.broker import CapacityFull
from kit.runtime.director_channel import DirectorChannel
from kit.runtime.dispatch import BudgetExhausted, Refused
from kit.runtime.journal import Conflict
from kit.runtime.workflow import begin_task
from test_effects import MemoryStore


class BootstrapFixture(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.store = MemoryStore()
        self.owner = dict(machine="m", terminal="t1")
        self.store.state.update(owner=self.owner, directorLaunch=dict(self.owner, id="d" * 64, state="launched"))
        self.cfg = dict(machine="m", project="r", automaticSources=True, witness=str(self.root / "head"), worktree=str(self.root))
        self.broker = Mock()
        self.broker.capacity.return_value = (3, ["t1"])
        self.enabled = Mock(return_value=True)
        self.channel = DirectorChannel(self.cfg, self.store, self.broker, Mock(), enabled=self.enabled)
        self.addCleanup(self.channel.close)
        self.channel.select = Mock(return_value=dict(next="no-eligible-task"))
        self.channel.dispatch = Mock(return_value=dict(id="a" * 64, stage="refinement"))

    def start(self, **kwargs):
        return first_action(self.channel, self.root, self.owner, 1, **kwargs)


class HandoffTests(BootstrapFixture):
    def test_a_handoff_is_claimed_before_it_is_sent_and_a_live_claim_blocks_a_second_send(self):
        with patch("kit.runtime.herdr.find_director", return_value="t1"), \
                patch.object(bootstrap.subprocess, "run", return_value=Mock(returncode=0)) as send:
            deliver_handoff(self.channel, self.owner, 1, "k")
            self.assertEqual(self.store.state["directorHandoffs"]["1"]["k"], "delivered")
            deliver_handoff(self.channel, self.owner, 1, "k")
            self.store.state["directorHandoffs"]["1"]["live"] = dict(until=int(time.time()) + 60)
            deliver_handoff(self.channel, self.owner, 1, "live")
            self.assertEqual(send.call_count, 1)
        with patch("kit.runtime.herdr.find_director", return_value="other"), patch.object(bootstrap.subprocess, "run") as send:
            deliver_handoff(self.channel, self.owner, 1, "other-terminal")
            send.assert_not_called()

    def test_a_failed_send_releases_the_claim_and_a_busy_journal_is_retried(self):
        claim = dict(until=1)
        self.store.state["directorHandoffs"] = {"1": {"k": claim}}
        original = self.store.append
        calls = []
        def busy(base, state):
            calls.append(base)
            if len(calls) == 1:
                raise Conflict()
            return original(base, state)
        with patch.object(self.store, "append", side_effect=busy):
            finish_handoff(self.store, self.owner, 1, "k", claim, False)
        self.assertEqual(len(calls), 2)
        self.assertNotIn("k", self.store.state["directorHandoffs"]["1"])
        tip = self.store.tip
        finish_handoff(self.store, dict(machine="other"), 1, "k", claim, True)
        self.assertEqual(self.store.tip, tip)


class QueueContinuationTests(BootstrapFixture):
    def test_settled_existing_pr_qa_is_handed_off_or_recorded_finished_and_new_work_is_woken(self):
        state = self.store.state
        state["epoch"] = 1
        state["actions"] = {k: dict(id=k, existingPr=True, stage="qa", status="settled", epoch=1, issue=i)
                            for k, i in (("done", 1), ("seen", 2), ("open", 3), ("gone", 4))}
        state["directorHandoffs"] = {"1": {"seen": "already-finished"}}
        binding = dict(project=dict(tracker=dict(completion=dict(finished=["Done"]))))
        statuses = {1: "Done", 3: "In Progress", 4: None}
        sent = []
        with patch("kit.runtime.config.project_binding", return_value=binding), \
                patch("kit.runtime.task_completion.task_status", side_effect=lambda b, issue: statuses[issue]), \
                patch.object(bootstrap, "deliver_handoff", side_effect=lambda *a: sent.append(a[3])), \
                patch.object(bootstrap, "first_action", return_value=dict(action=dict(next="existing-pr-qa", status="launched",
                                                                                  receipt="r1"))):
            continue_queue(self.channel, self.root, self.owner, 1)
            self.assertEqual(self.store.state["directorHandoffs"]["1"]["done"], "already-finished")
            self.assertEqual(sent, ["open", "launch/r1"])
            sent.clear()
            for route in ("resume-existing-pr", "reconcile-existing-task-history"):
                with patch.object(bootstrap, "first_action", return_value=dict(action=dict(
                        next=route, issues=[7, 8], head="h"))):
                    continue_queue(self.channel, self.root, self.owner, 1)
            self.assertIn("resume-existing-pr/[7, 8]/h", sent)
            self.assertIn("reconcile-existing-task-history/[7, 8]/h", sent)
            with patch.object(bootstrap, "first_action", return_value=dict(action=dict(
                    next="resolve-inconsistent-plan-history", issue=9))):
                continue_queue(self.channel, self.root, self.owner, 1)
            self.assertIn("resolve-inconsistent-plan-history/[9]/", sent)


class RecordAndStartGroupTests(BootstrapFixture):
    def test_bootstrap_state_changes_only_while_the_director_still_owns_the_epoch(self):
        self.assertEqual(record(self.store, self.owner, 1, lambda prior: dict(prior, cycle=2))["cycle"], 2)
        with self.assertRaisesRegex(Refused, "ownership changed"):
            record(self.store, dict(machine="other"), 1, lambda prior: prior)
        with patch.object(self.store, "append", side_effect=Conflict()), \
                self.assertRaisesRegex(Conflict, "changed during verification"):
            record(self.store, self.owner, 1, lambda prior: dict(prior, cycle=3))

    def test_a_sibling_that_cannot_launch_does_not_stop_the_selected_architect(self):
        for issue in (11, 12):
            begin_task(self.store.state, issue, ["Deliver"])
            self.store.state["tasks"][str(issue)].update(scope_evidence="v", slotEpoch=1, startGroup="o",
                                                         registrationOrigin="o" if issue == 11 else "x")
        self.store.state["epoch"] = 1
        def dispatch(area, packet, state):
            if packet["issue"] == 12:
                raise Refused("sibling held")
            return dict(id="a" * 64, stage="refinement")
        self.channel.dispatch.side_effect = dispatch
        _, state = self.store.read()
        self.assertEqual(dispatch_start_group(self.channel, self.root, state, 11, "o")["stage"], "refinement")
        self.enabled.return_value = False
        with self.assertRaisesRegex(Refused, "lost its authorization"):
            dispatch_start_group(self.channel, self.root, state, 11, "o")


class FirstActionRouteTests(BootstrapFixture):
    def test_hold_and_failure_routes_are_recorded_for_the_next_wake(self):
        table = [
            ("held", dict(select=LaunchHeld("project cap")), "await-project-admission"),
            ("capacity", dict(select=CapacityFull("full")), "observe-capacity"),
        ]
        for name, change, expected in table:
            with self.subTest(name):
                self.store.state.pop("directorBootstrap", None)
                self.channel.select.side_effect = change["select"]
                self.assertEqual(self.start()["action"]["next"], expected)
        self.store.state.pop("directorBootstrap", None)
        self.channel.select.side_effect = BudgetExhausted("spent")
        with self.assertRaises(BudgetExhausted):
            self.start()
        self.store.state.pop("directorBootstrap", None)
        self.channel.select.side_effect = None
        self.channel.select.return_value = dict(next="dispatch", issue=11)
        self.channel.dispatch.side_effect = BudgetExhausted("spent")
        self.assertEqual(self.start()["action"], dict(next="route-owner-decision", issue=11))
        self.store.state.pop("directorBootstrap", None)
        self.channel.dispatch.side_effect = CapacityFull("full")
        cycle = self.start()
        self.assertEqual((cycle["action"]["next"], cycle["pendingIssue"]), ("observe-capacity", 11))

    def test_authorization_or_instruction_changes_before_dispatch_refuse_the_start(self):
        self.channel.select.return_value = dict(next="dispatch", issue=11)
        self.channel.select.side_effect = lambda *a, **k: (self.store.state.update(owner=dict(machine="other")),
                                                           dict(next="dispatch", issue=11))[1]
        with self.assertRaisesRegex(Refused, "lost its project authorization"):
            self.start()
        self.store.state["owner"] = self.owner
        self.store.state.pop("directorBootstrap", None)
        self.channel.select.side_effect = None
        with patch.object(bootstrap, "effective", side_effect=[[], [dict(id="new")]]), \
                self.assertRaisesRegex(Refused, "instructions changed during Director bootstrap"):
            self.start()
        self.store.state["repairQueue"] = dict(epoch=1)
        self.store.state.pop("directorBootstrap", None)
        with patch("kit.runtime.review_repair.current_inventory", return_value=False), \
                patch("kit.runtime.review_repair.refresh_after_start"), patch("kit.runtime.config.project_binding"), \
                self.assertRaisesRegex(Refused, "current repair inventory is ready"):
            self.start()

    def test_an_unfinished_action_or_stranded_task_is_reconciled_instead_of_selecting_new_work(self):
        self.store.state["actions"] = {"x": dict(id="x", status="reserved", transport="not-sent", stage="refinement",
                                                 terminal=None)}
        self.channel.recover_delivery = Mock(side_effect=lambda row: dict(row, transport="sent"))
        with patch.object(bootstrap, "find_launch", return_value=None), \
                patch.object(bootstrap, "worker_launch_parent", return_value=None):
            action = self.start()["action"]
        self.channel.recover_delivery.assert_called_once()
        self.assertEqual((action["next"], action["receipt"], action["observed"]), ("reconcile-existing-action", "x", False))
        self.store.state["actions"] = {}
        self.store.state.pop("directorBootstrap", None)
        begin_task(self.store.state, 5, ["Deliver"])
        self.store.state["tasks"]["5"].update(scope_evidence="v", stage="development", active=False)
        with patch.object(bootstrap, "recovery_owns_stage", return_value=False):
            action = self.start(clock=lambda: 125)["action"]
        self.assertEqual(action, dict(next="reconcile-existing-stage", issue=5, stage="development"))
        self.assertEqual(self.store.state["directorBootstrap"]["wakeAt"], 180)
