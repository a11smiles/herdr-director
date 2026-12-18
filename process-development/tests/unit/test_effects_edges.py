"""Delivery reservations stay recoverable through lost journal writes, refusals and failed launches."""
import json
import subprocess
import unittest
from unittest.mock import patch

from kit.runtime import effects
from kit.runtime.dispatch import Refused
from kit.runtime.effects import NotDelivered, deliver, reconcile_launch, send_herdr, send_reserved
from kit.runtime.journal import Conflict
from test_effects import MemoryStore


class ConflictingStore(MemoryStore):
    """Rejects the first N appends as if another writer had advanced the journal."""

    def __init__(self, conflicts=0):
        super().__init__()
        self.conflicts = conflicts

    def append(self, base, state):
        if self.conflicts:
            self.conflicts -= 1
            raise Conflict()
        return super().append(base, state)


class SendHerdrTests(unittest.TestCase):
    def test_the_launched_terminal_is_named_and_unstartable_executables_are_not_delivered(self):
        reply = subprocess.CompletedProcess(["hc"], 0, json.dumps({"address": "t4"}))
        with patch.object(effects.subprocess, "run", return_value=reply) as run, patch.object(effects, "name_desktop_worker") as name:
            self.assertEqual(send_herdr(["hc", "run"]), "t4")
        run.assert_called_once()
        name.assert_called_once_with(["hc", "run"], "t4")
        for error in (FileNotFoundError(), PermissionError()):
            with self.subTest(error=error), patch.object(effects.subprocess, "run", side_effect=error), \
                    self.assertRaisesRegex(NotDelivered, "could not start"):
                send_herdr(["hc"])
        with patch.object(effects.subprocess, "run", side_effect=subprocess.TimeoutExpired("hc", 30)), self.assertRaises(subprocess.TimeoutExpired):
            send_herdr(["hc"])


class DeliverAdmissionTests(unittest.TestCase):
    def test_pre_admission_refusals_persist_and_conflicts_are_retried_until_the_journal_is_busy(self):
        store = ConflictingStore()
        seen = []

        def refuse(state, issue, stage, cause, epoch):
            seen.append(issue)
            state["marker"] = True
            return "needs a prior decision"
        with self.assertRaisesRegex(Refused, "needs a prior decision"):
            deliver(store, 10, "plan", "c", 1, lambda _: self.fail(), before_admit=refuse)
        self.assertTrue(store.state["marker"])
        store = ConflictingStore(conflicts=1)
        with self.assertRaisesRegex(Refused, "needs a prior decision"):
            deliver(store, 10, "plan", "c", 1, lambda _: self.fail(), before_admit=refuse)
        self.assertEqual(seen, [10, 10, 10])
        store = ConflictingStore(conflicts=20)
        with self.assertRaisesRegex(Conflict, "journal busy"):
            deliver(store, 10, "plan", "c", 1, lambda _: self.fail())
        uninitialized = ConflictingStore()
        uninitialized.read = lambda: (0, None)
        with self.assertRaisesRegex(Refused, "not initialized"):
            deliver(uninitialized, 10, "plan", "c", 1, lambda _: self.fail())
        retry = ConflictingStore(conflicts=1)
        self.assertEqual(deliver(retry, 10, "plan", "c", 1, lambda a: "t1", before_admit=lambda *a: None)["terminal"], "t1")


class SendReservedTests(unittest.TestCase):
    def reserved(self, store, issue=10):
        with patch.object(effects, "send_reserved", lambda *a: None):
            deliver(store, issue, "plan", "c", 1, lambda _: None)
        return next(iter(store.state["actions"]))

    def test_claims_are_epoch_fenced_retried_and_a_failed_launch_never_closes_a_stage(self):
        store = ConflictingStore()
        action_id = self.reserved(store)
        with self.assertRaisesRegex(Refused, "another owner epoch"):
            store.state["actions"][action_id]["epoch"] = 0
            send_reserved(store, action_id, 1, lambda _: "t")
        store.state["actions"][action_id]["epoch"] = 1
        store.conflicts = 20
        with self.assertRaisesRegex(Conflict, "claim needs reconciliation"):
            send_reserved(store, action_id, 1, lambda _: "t")
        store.conflicts = 1
        self.assertEqual(send_reserved(store, action_id, 1, lambda _: "t9")["terminal"], "t9")
        self.assertEqual(send_reserved(store, action_id, 1, lambda _: self.fail())["terminal"], "t9")
        # A launch recorded after the claim cannot be rewritten as a failure.
        store = ConflictingStore()
        action_id = self.reserved(store)

        def lost(row):
            store.state["actions"][action_id]["terminal"] = "t5"
            raise NotDelivered("x")
        with self.assertRaisesRegex(Refused, "conflicts with the recorded worker identity"):
            send_reserved(store, action_id, 1, lost)
        # A launch that never started is no turn, even as a stage's fifth: the Task keeps its stage and nobody is asked.
        store = ConflictingStore()
        action_id = self.reserved(store)
        store.state["tasks"] = {"10": dict(stage="plan", active=action_id)}
        store.state["actions"][action_id]["ordinal"] = 5
        store.state["actions"][action_id]["reviewAuthorization"] = dict(stop="s", permit="p")

        def refused(row):
            store.conflicts = 1
            raise NotDelivered("x")
        with patch("kit.runtime.reviews.assign_review") as assign, self.assertRaises(NotDelivered):
            send_reserved(store, action_id, 1, refused)
        task = store.state["tasks"]["10"]
        self.assertEqual((task["stage"], "exhaustedLaunch" in task, task["active"], task["reviewStop"], task["reviewPermit"]),
                         ("plan", False, None, "s", "p"))
        assign.assert_not_called()
        self.assertEqual(store.state["actions"][action_id]["launchError"], "x")
        busy = ConflictingStore()
        action_id = self.reserved(busy)

        def always_conflict(row):
            busy.conflicts = 50
            raise NotDelivered("x")
        with self.assertRaisesRegex(Conflict, "failed send needs admission"):
            send_reserved(busy, action_id, 1, always_conflict)
        receipt = ConflictingStore()
        action_id = self.reserved(receipt)

        def sent(row):
            receipt.conflicts = 50
            return "t3"
        with self.assertRaisesRegex(Conflict, "receipt needs reconciliation"):
            send_reserved(receipt, action_id, 1, sent)


class ReconcileLaunchTests(unittest.TestCase):
    def test_observations_recover_lost_receipts_only_for_the_owning_machine(self):
        store = ConflictingStore()
        store.state["owner"] = dict(machine="m", terminal="t1")
        action_id = SendReservedTests.reserved(None, store)
        with self.assertRaisesRegex(Refused, "active owner machine"):
            reconcile_launch(store, action_id, "other", lambda *a: "t")
        with self.assertRaisesRegex(Refused, "unknown reservation"):
            reconcile_launch(store, "z" * 64, "m", lambda *a: "t")
        self.assertEqual(reconcile_launch(store, action_id, "m", lambda *a: None)["status"], "reserved")
        calls = []
        store.conflicts = 1
        reconcile_launch(store, action_id, "m", lambda *a: calls.append(a) or "t8")
        self.assertEqual(calls, [(action_id, "t1")] * 2)
        self.assertEqual(store.state["actions"][action_id]["terminal"], "t8")
        self.assertEqual(reconcile_launch(store, action_id, "m", lambda *a: self.fail())["terminal"], "t8")
        store.state["actions"][action_id].update(status="reserved")
        store.conflicts = 50
        with self.assertRaisesRegex(Conflict, "journal busy"):
            reconcile_launch(store, action_id, "m", lambda *a: "t8")
        store.read = lambda: (0, None)
        with self.assertRaisesRegex(Refused, "active owner machine"):
            reconcile_launch(store, action_id, "m", lambda *a: "t")


if __name__ == "__main__":
    unittest.main()
