"""refill: recovery evidence, repair-worker release, dependency checks, notifications and acknowledgments."""
import subprocess
import unittest
from unittest.mock import Mock, patch

from kit.runtime import refill
from kit.runtime.admission import LaunchHeld
from kit.runtime.dispatch import Refused
from kit.runtime.journal import Conflict
from test_effects import MemoryStore

OWNER = dict(machine="m", terminal="t1")
RECEIPT = "r1"


class FlakyStore(MemoryStore):
    """Rejects the first `conflicts` appends the way a concurrent writer would."""

    def __init__(self, conflicts=0):
        super().__init__()
        self.conflicts, self.attempts = conflicts, 0

    def append(self, base, state):
        self.attempts += 1
        if self.conflicts:
            self.conflicts -= 1
            raise Conflict()
        return super().append(base, state)


class RecoveryEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.store = FlakyStore()
        self.cfg = dict(machine="m", worktree="/w", witness="/w/head", project="o/r")
        self.store.state.update(owner=OWNER, actions={RECEIPT: dict(issue=7)},
                                workerRefills={RECEIPT: dict(finished=True, evidenceState="await-source-readback")},
                                tasks={"7": dict(interruptedWorker=RECEIPT, stage="recover-development")})

    def recover(self, capture=None, enabled=lambda: True, terminal="t1"):
        with patch.object(refill, "capture", capture or Mock(return_value="evidence")), \
                patch.object(refill, "action_area", return_value="/area"):
            return refill.recover_evidence(self.cfg, self.store, RECEIPT, terminal, enabled)

    def test_evidence_is_captured_once_for_the_owning_director_and_the_still_interrupted_task(self):
        capture = Mock(return_value="evidence")
        self.store.conflicts = 2
        self.recover(capture)
        self.assertEqual(self.store.attempts, 3)
        self.assertEqual(self.store.state["actions"][RECEIPT]["interruptedEvidence"], "evidence")
        self.assertEqual(self.store.state["workerRefills"][RECEIPT]["evidenceState"], "captured")
        self.recover(capture)
        self.assertEqual(capture.call_count, 3)  # one per attempt; the stored evidence ends any further capture

    def test_other_directors_unfinished_workers_moved_tasks_and_unreadable_files_stop_recovery(self):
        for name, mutate, kwargs in (("not owner", lambda: None, dict(terminal="t9")), ("stopped", lambda: None, dict(enabled=lambda: False)),
                                     ("not finished", lambda: self.store.state["workerRefills"][RECEIPT].pop("finished"), {})):
            with self.subTest(name):
                mutate()
                with self.assertRaisesRegex(Refused, "owning Director and confirmed worker exit"):
                    self.recover(**kwargs)
                self.store.state["workerRefills"][RECEIPT]["finished"] = True
        for name, change in (("other worker", dict(interruptedWorker="other")), ("other stage", dict(stage="plan"))):
            with self.subTest(name):
                task = dict(self.store.state["tasks"]["7"])
                self.store.state["tasks"]["7"].update(change)
                with self.assertRaisesRegex(Refused, "no longer belongs to this Task"):
                    self.recover()
                self.store.state["tasks"]["7"] = task
        for error in (OSError("x"), KeyError("y"), ValueError("z")):
            with self.subTest(error=type(error).__name__), self.assertRaises(LaunchHeld):
                self.recover(Mock(side_effect=error))
        self.assertNotIn("interruptedEvidence", self.store.state["actions"][RECEIPT])
        self.store.conflicts = 99
        with self.assertRaisesRegex(Conflict, "changed during recovery"):
            self.recover()


class ReleaseRepairTests(unittest.TestCase):
    def setUp(self):
        self.store = FlakyStore()
        self.action = dict(issue=7, status="acknowledged", terminal="t2", epoch=1)
        self.store.state.update(owner=OWNER, actions={RECEIPT: dict(self.action)}, repairQueue=dict(routes=[
            dict(issue=7, selection=dict(receipt=RECEIPT), checkedSlot="slot"), dict(issue=8, selection=dict(receipt="x"), checkedSlot="slot")]))
        self.area = Mock()
        self.area.__truediv__ = Mock(return_value=Mock(exists=Mock(return_value=False)))

    def release(self, enabled=lambda: True, area=None):
        return refill.release_repair(self.store, RECEIPT, OWNER, dict(self.action), area or self.area, enabled)

    def test_a_vanished_repair_worker_settles_as_interrupted_and_frees_only_its_own_route(self):
        self.store.conflicts = 1
        settled = self.release()
        self.assertEqual((settled["status"], settled["disposition"]), ("settled", "interrupted"))
        routes = self.store.state["repairQueue"]["routes"]
        self.assertEqual(routes[0], dict(issue=7))
        self.assertEqual(routes[1]["selection"], dict(receipt="x"))
        self.assertEqual(self.store.attempts, 2)

    def test_a_stopped_director_a_moved_receipt_or_an_existing_settlement_leaves_the_repair_unchanged(self):
        existing = Mock(exists=Mock(return_value=True))
        moved = Mock()
        moved.__truediv__ = Mock(return_value=existing)
        self.assertIsNone(self.release(enabled=lambda: False))
        self.assertIsNone(self.release(area=moved))
        self.store.state["actions"][RECEIPT]["terminal"] = "t9"
        self.assertIsNone(self.release())
        self.store.state["actions"][RECEIPT].update(terminal="t2", status="launched")
        self.assertIsNone(self.release())
        self.assertEqual(self.store.attempts, 0)
        self.store.state["actions"][RECEIPT]["status"] = "acknowledged"
        self.store.conflicts = 99
        with self.assertRaisesRegex(Conflict, "repair worker exit changed"):
            self.release()


class DependencyNotificationTests(unittest.TestCase):
    def setUp(self):
        self.store = FlakyStore()
        self.cfg = dict(machine="m", project="o/r", worktree="/w")
        self.dep = dict(evidence="e1", cycles=[], due=10, leaves=[7], release={})
        self.store.state.update(owner=OWNER, epoch=1, project="o/r", directorLaunch=dict(id="a" * 64), tasks={"7": dict(stage="recover-development")},
                                workerRefills={RECEIPT: dict(issue=7, signal={"kind": "WAITING"}, dependencies=self.dep)})
        self.enabled = True
        self.channel = Mock(store=self.store, cfg=self.cfg, enabled=lambda: self.enabled)

    def deliver(self, run, now=20, terminal="t1"):
        with patch("kit.runtime.herdr.find_director", return_value=terminal), patch("kit.runtime.herdr.address", side_effect=lambda t: t):
            return refill.dependency_delivery(self.channel, RECEIPT, OWNER, 1, clock=lambda: now, run=run)

    def delivery(self):
        return self.store.state["workerRefills"][RECEIPT]["dependencies"].get("delivery")

    def test_each_graph_is_announced_once_and_the_transport_result_is_kept_even_when_unconfirmed(self):
        for run, expected in ((Mock(return_value=Mock(returncode=0)), "sent"), (Mock(return_value=Mock(returncode=2)), "delivery-failed"),
                              (Mock(side_effect=OSError), "delivery-unconfirmed"),
                              (Mock(side_effect=subprocess.TimeoutExpired("hc", 10)), "delivery-unconfirmed")):
            with self.subTest(expected=expected):
                self.store.state["workerRefills"][RECEIPT]["dependencies"].pop("delivery", None)
                self.deliver(run)
                self.assertEqual(self.delivery(), dict(state=expected, at=20))
                self.assertEqual(run.call_args.args[0], ["hc", "send", "t1", "start"])
        self.store.state["workerRefills"][RECEIPT]["dependencies"].pop("delivery")
        for name, change in (("not due", lambda: None), ("stopped", lambda: setattr(self, "enabled", False))):
            with self.subTest(name):
                change()
                run = Mock()
                self.deliver(run, now=5 if name == "not due" else 20)
                run.assert_not_called()
                self.assertIsNone(self.delivery())
        self.enabled = True
        self.store.state["tasks"]["7"]["stage"] = "plan"
        self.store.state["workerRefills"][RECEIPT]["finished"] = True
        self.deliver(Mock())
        self.assertIsNone(self.delivery())
        self.store.state["workerRefills"][RECEIPT].pop("finished")
        self.deliver(Mock(), terminal="other")
        self.assertEqual(self.delivery()["state"], "delivery-failed")

    def test_a_changed_graph_or_owner_while_sending_abandons_the_result_and_conflicts_are_bounded(self):
        def rewrite(**changes):
            def run(*args, **kwargs):
                if "owner" in changes:
                    self.store.state["owner"] = changes["owner"]
                else:
                    self.store.state["workerRefills"][RECEIPT]["dependencies"].update(changes)
                return Mock(returncode=0)
            return Mock(side_effect=run)
        self.deliver(rewrite(evidence="e2"))
        self.assertEqual(self.delivery(), dict(state="claimed", at=20))
        self.store.state["workerRefills"][RECEIPT]["dependencies"].update(evidence="e1")
        self.store.state["workerRefills"][RECEIPT]["dependencies"].pop("delivery")
        self.deliver(rewrite(owner=dict(machine="x", terminal="y")))
        self.assertEqual(self.delivery(), dict(state="claimed", at=20))
        self.store.state["owner"] = OWNER
        self.store.state["workerRefills"][RECEIPT]["dependencies"].pop("delivery")
        def conflicting(*args, **kwargs):
            self.store.conflicts = 99
            return Mock(returncode=0)
        with self.assertRaisesRegex(Conflict, "notification awaits readback"):
            self.deliver(Mock(side_effect=conflicting))

    def test_acknowledgment_belongs_to_the_current_director_and_retries_a_concurrent_writer(self):
        graph = dict(issue=7, leaves=[7])
        evidence = refill.hashlib.sha256(refill.canonical(graph)).hexdigest()
        self.store.state["workerRefills"][RECEIPT]["dependencies"].update(evidence=evidence, delivery=dict(state="sent", at=3))
        for owner, epoch in ((dict(machine="x", terminal="y"), 1), (OWNER, 2)):
            with self.assertRaisesRegex(Refused, "belongs to the current Director"):
                refill.acknowledge_dependencies(self.store, owner, epoch, graph)
        self.store.conflicts = 2
        refill.acknowledge_dependencies(self.store, OWNER, 1, graph, clock=lambda: 50)
        self.assertEqual(self.delivery(), dict(state="acknowledged", at=3, acknowledgedAt=50))
        attempts = self.store.attempts
        refill.acknowledge_dependencies(self.store, OWNER, 1, graph)
        self.assertEqual(self.store.attempts, attempts)
        self.store.state["workerRefills"][RECEIPT]["dependencies"]["delivery"]["state"] = "claimed"
        self.store.conflicts = 99
        with self.assertRaisesRegex(Conflict, "acknowledgment changed"):
            refill.acknowledge_dependencies(self.store, OWNER, 1, graph)

    def test_dependency_checks_wait_for_the_owner_a_signal_the_project_and_an_actual_change(self):
        owner = OWNER
        graph = dict(issue=7, leaves=[7], cycles=[], edges={"7": []})
        def refresh(**kwargs):
            with patch.object(refill, "project_binding", return_value=dict(slug="o/r")):
                return refill.refresh_dependencies(self.channel, RECEIPT, owner, 1, clock=lambda: 100,
                                                   observe=Mock(return_value=graph), **kwargs)
        row = self.store.state["workerRefills"][RECEIPT]
        row.pop("dependencies")
        self.enabled = False
        self.assertIsNone(refresh())
        self.enabled = True
        row["signal"] = None
        self.assertIsNone(refresh())
        row["signal"] = {"kind": "WAITING"}
        first = refresh()
        self.assertEqual((first["checkAt"], first["leaves"], first["due"]), (160, [7], 100 + 1800))
        attempts = self.store.attempts
        self.assertEqual(refresh(), first)
        self.assertEqual(self.store.attempts, attempts)
        with patch.object(refill, "project_binding", return_value=dict(slug="o/r")):
            later = refill.refresh_dependencies(self.channel, RECEIPT, owner, 1, clock=lambda: 300,
                                                observe=Mock(return_value=graph))
        self.assertEqual((later["checkAt"], later["due"]), (360, first["due"]))
        self.assertEqual(self.store.attempts, attempts + 1)
        with patch.object(refill, "project_binding", return_value=dict(slug="o/r")):
            self.assertEqual(refill.refresh_dependencies(self.channel, RECEIPT, owner, 1, clock=lambda: 300, force=True,
                                                         observe=Mock(return_value=graph)), later)
        self.assertEqual(self.store.attempts, attempts + 1)
        with patch.object(refill, "project_binding", return_value=dict(slug="elsewhere")), \
                self.assertRaisesRegex(Refused, "belongs to another project"):
            refill.refresh_dependencies(self.channel, RECEIPT, owner, 1, clock=lambda: 900, force=True)
        with patch.object(refill, "check_epoch") as epoch, patch.object(refill, "refresh_dependencies") as one, \
                patch.object(refill, "resume_released_dependency") as two, patch.object(refill, "dispatch_dependency_leaf") as three, \
                patch.object(refill, "dependency_delivery") as four:
            order = []
            for name, mock in (("refresh", one), ("resume", two), ("dispatch", three), ("deliver", four)):
                mock.side_effect = lambda *a, _n=name, **k: order.append(_n)
            refill.check_dependency_wait(self.channel, RECEIPT, owner, 1, force=True)
        self.assertEqual(order, ["refresh", "resume", "dispatch", "deliver"])
        self.assertTrue(one.call_args.kwargs["force"])
