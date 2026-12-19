import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from kit.runtime import monitor
from kit.runtime.dispatch import Refused
from kit.runtime.journal import Conflict
from kit.runtime.monitor import observe_missing_verdict, reconcile_ack, release_rate_holds, retain_rate_hold
from test_effects import MemoryStore


class ReconcileAckEdgeTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore()
        self.store.state["owner"] = dict(machine="m", terminal="d")
        self.key = "k" * 64
        self.row = dict(epoch=1, issue=7, stage="plan", status="reserved", transport="not-sent", reservedAt=100)
        self.store.state["actions"][self.key] = self.row
        self.store.state["tasks"] = {"7": dict(active=self.key)}
        self.cfg = dict(project="r", machine="m", worktree="/wt", acknowledgmentDeadlineSeconds=10)
        self.send = Mock(return_value="worker")

    def run_it(self, *, now=200, find=None, cfg=None, enabled=lambda: True):
        return reconcile_ack(cfg or self.cfg, self.store, self.key, enabled, dict(plan=self.send), now=lambda: now,
                             find=find or Mock(return_value=None))

    def test_only_the_current_owner_epoch_and_open_assignments_are_reconciled(self):
        tip = self.store.tip
        variants = {
            "foreign machine": lambda: self.store.state["owner"].update(machine="x"),
            "other project": lambda: self.store.state.update(project="other"),
            "retired": lambda: self.store.state.update(retirement=True),
            "settled": lambda: self.row.update(status="settled"),
            "old epoch": lambda: self.row.update(epoch=0),
        }
        for name, mutate in variants.items():
            saved = copy.deepcopy(self.store.state)
            mutate()
            self.row = self.store.state["actions"][self.key]
            with self.subTest(name):
                self.run_it()
                self.assertEqual(self.store.tip, tip)
            self.store.state = saved
            self.row = saved["actions"][self.key]
        self.run_it(cfg=dict(self.cfg, acknowledgmentDeadlineSeconds=0))
        self.send.assert_not_called()
        self.assertEqual(self.store.tip, tip)

    def test_a_reservation_without_a_send_time_is_first_observed_then_given_the_normal_deadline(self):
        del self.row["reservedAt"]
        self.run_it(now=500)
        self.assertEqual(self.store.state["actions"][self.key]["firstObservedAt"], 500)
        tip = self.store.tip
        self.run_it(now=505)
        self.assertEqual(self.store.tip, tip)
        self.send.assert_not_called()

    def test_unreadable_or_mismatched_inventories_are_recorded_as_unverified_and_never_resend(self):
        for name, find in (("unreadable", Mock(side_effect=OSError("herdr"))),
                           ("other terminal", Mock(return_value="foreign"))):
            self.store.state["actions"][self.key] = self.row = dict(self.row, terminal="mine", transport="not-sent")
            with self.subTest(name):
                self.run_it(find=find)
                self.send.assert_not_called()
                note = self.store.state["actions"][self.key]["unconfirmed"]
                self.assertEqual((note["next"], note["terminal"], note["inventoryVerified"]),
                                 ("await-fresh-worker-ack", None if name == "unreadable" else "foreign", False))
        self.row = self.store.state["actions"][self.key]
        self.row.update(transport="not-sent", status="reserved")
        self.store.state["owner"] = dict(machine="m", terminal="d")
        class Racing(MemoryStore):
            lost = 0
            def append(inner, base, state):
                if inner.lost < 20:
                    inner.lost += 1
                    raise Conflict()
                return super().append(base, state)
        busy = Racing()
        busy.state = copy.deepcopy(self.store.state)
        busy.state["actions"][self.key].pop("unconfirmed", None)
        busy.state["actions"][self.key].update(transport="send-claimed", terminal=None)
        with self.assertRaisesRegex(Conflict, "reconciliation changed"):
            reconcile_ack(self.cfg, busy, self.key, lambda: True, dict(plan=self.send), now=lambda: 200,
                          find=Mock(return_value=None))


class RateHoldEdgeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = MemoryStore()
        self.receipt = "a" * 64
        self.digest = "b" * 64
        self.store.state.update(owner=dict(machine="m", terminal="t"), project="r")
        self.store.state["actions"][self.receipt] = dict(epoch=1, issue=12, stage="qa", status="acknowledged")
        self.cfg = dict(machine="m", project="r", witness=self.tmp.name + "/w")

    def request(self, **changes):
        return dict(dict(schema=1, operation="rate-limit", project="r", epoch=1, issue=12, stage="qa", cause=self.receipt,
                         target=self.digest, expires=10 ** 12), **changes)

    def retain(self, raw=b'{"bucket":"rest","wakeAt":300}', request=None):
        signed = request or self.request(), self.digest, raw
        with patch("kit.runtime.incidental.signed_report", return_value=signed):
            retain_rate_hold(self.cfg, self.store, Path("/fixture"), self.receipt, Path("/fixture/report"))

    def test_only_a_well_formed_unexpired_hold_for_this_receipt_is_retained(self):
        for raw in (b'[]', b'{"bucket":"rest"}', b'{"bucket":"other","wakeAt":1}', b'{"bucket":"rest","wakeAt":"1"}',
                    b'{"bucket":"rest","wakeAt":0}', b'{"bucket":"rest","wakeAt":9007199254740992}',
                    b'{"bucket":"rest","wakeAt":1,"extra":1}'):
            with self.subTest(raw), self.assertRaisesRegex(Refused, "invalid tracker hold"):
                self.retain(raw)
        for changes in (dict(issue=13), dict(expires="soon"), dict(cause="c" * 64), dict(epoch=2)):
            with self.subTest(changes), self.assertRaisesRegex(Refused, "differs from the assigned receipt"):
                self.retain(request=self.request(**changes))
        with self.assertRaisesRegex(Refused, "signature expired"):
            self.retain(request=self.request(expires=1))
        self.assertNotIn("rateHolds", self.store.state["actions"][self.receipt])
        self.retain()
        self.assertEqual(self.store.state["actions"][self.receipt]["rateHolds"][self.digest]["bucket"], "rest")
        class Busy(MemoryStore):
            def append(inner, base, state):
                raise Conflict()
        busy = Busy()
        busy.state = copy.deepcopy(self.store.state)
        busy.state["actions"][self.receipt].pop("rateHolds")
        self.store = busy
        with self.assertRaisesRegex(Conflict, "tracker hold changed"):
            self.retain()

    def test_due_holds_are_released_once_and_their_wake_grants_are_published_only_while_enabled(self):
        hold = dict(bucket="rest", wakeAt=100, observedAt=1)
        self.store.state["actions"][self.receipt]["rateHolds"] = {self.digest: hold, "later": dict(hold, wakeAt=10 ** 9)}
        area = Path(self.tmp.name) / "area"
        (area / "grant").mkdir(parents=True)
        with patch("kit.runtime.worker_receipts.action_area", return_value=area), \
                patch("kit.runtime.worker_receipts.publish_grant_reply") as publish:
            release_rate_holds(self.cfg, self.store, self.receipt, lambda: False, 200)
            publish.assert_not_called()
            release_rate_holds(self.cfg, self.store, self.receipt, lambda: True, 200)
            holds = self.store.state["actions"][self.receipt]["rateHolds"]
            self.assertEqual((holds[self.digest]["releasedAt"], "releasedAt" in holds["later"]), (200, False))
            self.assertEqual(publish.call_args.args[0], area / "grant" / f"wake-{self.digest}.json")
            self.assertEqual(publish.call_args.args[1], dict(receipt=self.receipt, request=self.digest, wakeAt=100))
            publish.reset_mock()
            (area / "grant" / f"wake-{self.digest}.json").write_text("{}")
            tip = self.store.tip
            release_rate_holds(self.cfg, self.store, self.receipt, lambda: True, 300)
            publish.assert_not_called()
            self.assertEqual(self.store.tip, tip)
            self.store.state["actions"][self.receipt]["status"] = "settled"
            release_rate_holds(self.cfg, self.store, self.receipt, lambda: True, 300)
            publish.assert_not_called()


class MissingVerdictEdgeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = MemoryStore()
        self.receipt = "r" * 64
        self.store.state["owner"] = dict(machine="m", terminal="d")
        self.store.state["actions"][self.receipt] = dict(epoch=1, issue=7, stage="plan", status="acknowledged", terminal="w")
        self.store.state["tasks"] = {"7": dict(active=self.receipt, stage="plan")}
        self.area = Path(self.tmp.name) / "area"
        (self.area / "grant").mkdir(parents=True)
        (self.area / "outbox").mkdir()
        self.cfg = dict(project="r", machine="m", worktree="/wt", acknowledgmentDeadlineSeconds=100)

    def observe(self, *, info=None, enabled=lambda: True, **kw):
        with patch("kit.runtime.worker_receipts.action_area", return_value=self.area), \
                patch("kit.runtime.reviews.assign_review", return_value="assigned") as assign:
            result = observe_missing_verdict(self.cfg, self.store, self.receipt, enabled, read=Mock(return_value=info),
                                             clock=lambda: 1000, probe=kw.get("probe"))
        return result, assign

    def test_a_finished_review_terminal_without_a_verdict_is_referred_once_and_everything_else_waits(self):
        tip = self.store.tip
        for name, setup in {"disabled": dict(enabled=lambda: False),
                            "no terminal": dict(info=None),
                            "other terminal": dict(info=dict(address="x", state="finished")),
                            "still live": dict(info=dict(address="w", state="live"))}.items():
            with self.subTest(name):
                result, assign = self.observe(**setup)
                self.assertIsNone(result)
                assign.assert_not_called()
                self.assertEqual(self.store.tip, tip)
        (self.area / "outbox" / "settle.json").write_text("{}")
        self.assertIsNone(self.observe(info=dict(address="w", state="finished"))[0])
        self.assertEqual(self.store.tip, tip)
        (self.area / "outbox" / "settle.json").unlink()
        result, assign = self.observe(info=dict(address="w", state="finished", exit_code=3))
        self.assertEqual(result, "assigned")
        action = self.store.state["actions"][self.receipt]
        self.assertEqual((action["status"], action["disposition"], action["settledAt"]), ("settled", "referred-to-owner", 1000))
        self.assertEqual(action["missingVerdict"], dict(terminal="w", exitCode=3, priorStatus="acknowledged"))
        self.assertEqual(self.store.state["tasks"]["7"]["stage"], "owner-decision")
        self.assertIsNone(self.store.state["tasks"]["7"]["active"])
        self.assertEqual(assign.call_args.args[2], 100)
        again, _ = self.observe(info=dict(address="w", state="finished"))
        self.assertIsNone(again)

    def test_a_live_qa_worker_is_only_probed_when_due_and_tracks_one_test_until_it_exits(self):
        action = self.store.state["actions"][self.receipt]
        action.update(stage="qa", reservedAt=0)
        live = dict(address="w", state="live")
        action["reservedAt"] = 950
        probe = Mock(return_value=dict(state="unknown"))
        self.assertIsNone(self.observe(info=live, probe=probe)[0])
        probe.assert_not_called()
        action["reservedAt"] = 0
        self.assertIsNone(self.observe(info=live, probe=probe)[0])
        probe.assert_called_once()
        subject = dict(run="r1", pid=5, container="c1")
        with patch.object(monitor, "request_qa_result") as request:
            self.assertIsNone(self.observe(info=live, probe=Mock(return_value=dict(state="running", **subject)))[0])
            progress = self.store.state["actions"][self.receipt]["qaProgress"]
            self.assertEqual((progress["state"], progress["test"], progress["checkAt"]), ("verified-test", subject, 1100))
            request.assert_not_called()
            progress["checkAt"] = 0
            self.assertIsNone(self.observe(info=live, probe=Mock(return_value=dict(state="exited", **subject)))[0])
            self.assertEqual(self.store.state["actions"][self.receipt]["qaProgress"]["state"], "collect-report")
            request.assert_called_once_with("w")
            self.store.state["actions"][self.receipt]["qaProgress"]["checkAt"] = 0
            result, assign = self.observe(info=live, probe=Mock(return_value=dict(state="exited", **subject)))
        self.assertEqual(result, "assigned")
        self.assertEqual(self.store.state["actions"][self.receipt]["missingVerdict"]["exitedTest"], subject)


if __name__ == "__main__":
    unittest.main()


class PassStepTests(unittest.TestCase):
    def test_a_step_that_loses_the_journal_runs_again_and_a_failed_step_says_where_without_ending_the_pass(self):
        said, turns = [], []
        def racing():
            turns.append(1)
            if len(turns) < 3:
                raise Conflict("project changed during machine admission")
            return "done"
        self.assertEqual(monitor.DeliveryWatch.step(None, "Task recovery", racing, out=said.append), "done")
        self.assertEqual(len(turns), 3)
        self.assertTrue(said[0].startswith("Task recovery repeated (2 of 4): the journal changed under it"), said)
        def refused():
            raise Refused("Director changed")
        self.assertIsNone(monitor.DeliveryWatch.step(None, "Existing PR routing", refused, out=said.append))
        self.assertIn("Existing PR routing pending Refused 'Director changed' at test_monitor_edges.py", said[-1])
        def lost():
            raise Conflict("still moving")
        self.assertIsNone(monitor.DeliveryWatch.step(None, "Worker refill", lost, out=said.append))
        self.assertIn("Worker refill pending Conflict 'still moving'", said[-1])
