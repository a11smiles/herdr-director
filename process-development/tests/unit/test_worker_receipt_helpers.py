"""worker_receipts helpers: the outbox reader, the repair fence and the repair publication record."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime import worker_receipts as wr
from kit.runtime.dispatch import Refused
from kit.runtime.journal import Conflict
from test_effects import MemoryStore

ACTION = "a" * 64


class EarlyAcknowledgmentTests(unittest.TestCase):
    def test_an_acknowledgment_that_beat_its_launch_record_is_not_a_refusal_and_any_other_is(self):
        store = MemoryStore()
        store.state["actions"][ACTION] = dict(id=ACTION, status="reserved", transport="send-claimed", sendClaimedAt=100)
        early = Refused(wr.EARLY_ACK)
        waits = lambda at=130, error=early: wr.launch_unrecorded(store, ACTION, error, clock=lambda: at)
        self.assertTrue(waits())
        # a launch that is still unrecorded five minutes on, another refusal, and a recorded terminal are all said
        self.assertFalse(waits(at=100 + wr.LAUNCH_RECORD_SECONDS))
        self.assertFalse(waits(error=Refused("target action mismatch")))
        self.assertFalse(waits(error=KeyError("terminal")))
        store.state["actions"][ACTION].update(status="launched", terminal="t9")
        self.assertFalse(waits())
        self.assertFalse(wr.launch_unrecorded(None, ACTION, early))


class OutboxTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.area = Path(folder.name)
        (self.area / "outbox").mkdir()

    def write(self, op, request=None, extra=0):
        request = request or dict(operation=op, cause=ACTION)
        text = json.dumps(dict(request=request, signature="s"))
        (self.area / "outbox" / (op + ".json")).write_text(text + " " * extra)

    def test_a_missing_receipt_is_not_yet_written_and_a_signed_one_is_returned_whole(self):
        self.assertIsNone(wr.read_outbox(self.area, "ack", ACTION))
        self.write("ack")
        self.assertEqual(wr.read_outbox(self.area, "ack", ACTION), dict(request=dict(operation="ack", cause=ACTION), signature="s"))

    def test_a_receipt_that_is_not_a_small_regular_file_for_this_grant_is_refused(self):
        os.mkfifo(self.area / "outbox/ack.json")
        with self.assertRaisesRegex(Refused, "regular file"):
            wr.read_outbox(self.area, "ack", ACTION)
        (self.area / "outbox/ack.json").unlink()
        self.write("ack", extra=131072)
        with self.assertRaisesRegex(Refused, "too large"):
            wr.read_outbox(self.area, "ack", ACTION)
        for name, request in (("operation", dict(operation="settle", cause=ACTION)),
                              ("cause", dict(operation="ack", cause="b" * 64))):
            self.write("ack", request)
            with self.subTest(name), self.assertRaisesRegex(Refused, "outside its grant"):
                wr.read_outbox(self.area, "ack", ACTION)


class RepairPublicationTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore()
        self.owner = dict(machine="m")
        self.store.state.update(owner=self.owner, actions={ACTION: dict(head="h" * 40)})
        self.action = dict(epoch=1, head="h" * 40)

    def record(self, publication="published", state=None):
        return wr.record_repair_publication(self.store, state or dict(owner=self.owner), self.action, ACTION, publication)

    def test_the_publication_is_recorded_once_and_a_recorded_one_is_never_overwritten(self):
        self.record()
        self.assertEqual(self.store.state["actions"][ACTION]["repairPublication"], "published")
        tip = self.store.tip
        self.record("superseded")
        self.assertEqual((self.store.tip, self.store.state["actions"][ACTION]["repairPublication"]), (tip, "published"))

    def test_a_moved_epoch_head_owner_or_retirement_refuses_and_a_lost_race_is_retried_then_reconciled(self):
        for name, change in (("epoch", dict(epoch=2)), ("owner", dict(owner=dict(machine="other"))),
                             ("retired", dict(retirement=dict(at=1)))):
            self.store.state.update(change)
            with self.subTest(name), self.assertRaisesRegex(Refused, "lost its confirmed revision"):
                self.record()
            self.store.state.update(epoch=1, owner=self.owner)
            self.store.state.pop("retirement", None)
        self.store.state["actions"][ACTION]["head"] = "x" * 40
        with self.assertRaisesRegex(Refused, "lost its confirmed revision"):
            self.record()
        self.store.state["actions"][ACTION]["head"] = "h" * 40
        real = self.store.append
        attempts = []
        def flaky(base, state):
            attempts.append(base)
            if len(attempts) < 3:
                raise Conflict()
            return real(base, state)
        self.store.append = flaky
        self.record()
        self.assertEqual(len(attempts), 3)
        self.store.append = Mock(side_effect=Conflict())
        self.store.state["actions"][ACTION].pop("repairPublication")
        with self.assertRaisesRegex(Conflict, "awaits journal confirmation"):
            self.record()
        self.assertEqual(self.store.append.call_count, 8)

    def test_the_fence_holds_only_while_the_enabled_owner_keeps_the_epoch_and_project(self):
        binding = dict(slug="o/r")
        cfg = dict(project="o/r")
        state = dict(owner=self.owner)
        def fence(enabled=lambda: True, binding=binding):
            return wr.repair_fence(cfg, self.store, state, self.action, binding, enabled)()
        fence()
        for name, call in (("no enabled", lambda: fence(enabled=None)), ("disabled", lambda: fence(lambda: False)),
                           ("project", lambda: fence(binding=dict(slug="x/y")))):
            with self.subTest(name), self.assertRaisesRegex(Refused, "lost its project owner"):
                call()
        self.store.state["owner"] = dict(machine="other")
        with self.assertRaisesRegex(Refused, "lost its project owner"):
            fence()
        self.store.state.update(owner=self.owner, epoch=2)
        with self.assertRaisesRegex(Refused, "lost its project owner"):
            fence()
        self.store.state.update(epoch=1, retirement=dict(at=1))
        with self.assertRaisesRegex(Refused, "lost its project owner"):
            fence()
