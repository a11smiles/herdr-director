import copy
import unittest
from kit.runtime.effects import deliver
from kit.runtime.dispatch import new_state, Refused
from kit.runtime.journal import Conflict


def intake_context(cfg, store, binding, queue, claimed=(), epoch=1, enabled=lambda: True, *, observe=None, ready=None,
                   inspect=None, import_merge=None, clock=None, origin=None, coverage=None, repair_issue=None,
                   capacity=None, pending=()):
    """The registration pass register_selected builds, for tests that exercise one of its steps directly."""
    from kit.runtime import scope_intake
    cutoff = scope_intake.intake_start(store, cfg["machine"], epoch, enabled)
    _, initial = store.read()
    return scope_intake._Intake(
        cfg=cfg, store=store, binding=binding, queue=queue, claimed=list(claimed), epoch=epoch, enabled=enabled,
        observe=observe or scope_intake.observe_scope, ready=ready or scope_intake.ready_in_checkout,
        inspect=inspect or scope_intake.inspect_existing_task, import_merge=import_merge or scope_intake.import_landed_task,
        clock=clock or __import__("time").time, origin=origin, coverage=coverage, repair_issue=repair_issue,
        capacity=capacity, cutoff=cutoff, legacy=[], pending=list(pending),
        receipts=initial.get("migrationInventory", {}))


class MemoryStore:
    def __init__(self):
        self.state = new_state("r")
        self.state["epoch"] = 1
        self.tip = 0

    def read(self):
        return self.tip, copy.deepcopy(self.state)

    def append(self, base, state):
        if base != self.tip:
            raise Conflict()
        self.state = copy.deepcopy(state)
        self.tip += 1
        return self.tip


class EffectsTests(unittest.TestCase):
    def test_worker_grant_is_released_only_for_a_provably_unsent_launch(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from kit.runtime.effects import NotDelivered
        from kit.runtime.worker_receipts import granted_launch
        with TemporaryDirectory() as tmp, patch("kit.runtime.worker_receipts.release") as release:
            area=Path(tmp)
            (area/"grant").mkdir()
            key=area/"grant/key"
            key.touch()
            with self.assertRaises(TimeoutError), granted_launch(area,"org/project","receipt"):
                raise TimeoutError("delivery unknown")
            self.assertTrue(key.exists())
            release.assert_not_called()
            with self.assertRaises(NotDelivered), granted_launch(area,"org/project","receipt"):
                raise NotDelivered("exec refused")
            release.assert_called_once_with(area,"org/project","receipt")
            self.assertFalse(key.exists())

    def setUp(self):
        self.db = MemoryStore()
        self.args = (self.db, 10, "plan", "criterion-gap", 1)

    def test_retry_after_send_recovers_the_existing_receipt(self):
        sends = []

        def send(action):
            sends.append(action["id"])
            return "t"

        self.assertEqual(deliver(*self.args, send)["terminal"], "t")
        self.assertEqual(deliver(*self.args, send)["terminal"], "t")
        self.assertEqual(len(sends), 1)

    def test_crash_after_external_effect_never_sends_again(self):
        sends = []

        def interrupted(action):
            sends.append(action["id"])
            raise TimeoutError()

        with self.assertRaises(TimeoutError):
            deliver(*self.args, interrupted)
        self.assertEqual(deliver(*self.args, interrupted)["status"], "reserved")
        self.assertEqual(len(sends), 1)

    def test_stale_owner_and_unconfirmed_project_never_send(self):
        self.db.state["epoch"] = 2
        with self.assertRaises(Refused):
            deliver(*self.args, lambda _: self.fail())

    def test_restart_after_reservation_before_transport_claim_can_send_once(self):
        original=self.db.append
        def interrupt(base,state):
            original(base,state)
            raise TimeoutError("lost reservation response")
        self.db.append=interrupt
        with self.assertRaises(TimeoutError):
            deliver(*self.args,lambda _:self.fail("transport started before its claim"))
        self.db.append=original
        sent=[]
        def send(action):
            sent.append(action["id"])
            return "t"
        recovered=deliver(*self.args,send)
        self.assertEqual(recovered["terminal"],"t")
        self.assertEqual(deliver(*self.args,send),recovered)
        self.assertEqual(sent,[recovered["id"]])

    def test_failed_exec_releases_the_slot_but_preserves_the_attempt(self):
        from kit.runtime.effects import send_herdr
        from kit.runtime.machine_capacity import reservations
        self.db.state["owner"]=dict(machine="m",terminal="t1")
        def send(row):
            self.db.state.setdefault("tasks",{})["10"]=dict(stage="plan",active=row["id"])
            return send_herdr(["/nonexistent-herdr-vetting-fixture/hc"])
        with self.assertRaisesRegex(Refused,"could not start"):
            deliver(*self.args,send)
        self.assertFalse(reservations(self.db.state,"m"))
        self.assertIsNone(self.db.state["tasks"]["10"]["active"])
        original,=self.db.state["actions"].values()
        self.assertEqual(original["disposition"],"not-delivered")
        next_worker=deliver(self.db,11,"plan","next",1,lambda _:"t2")
        self.assertEqual(next_worker["terminal"],"t2")
        self.assertEqual(self.db.state["stages"]["10/plan"],[original["id"]])
