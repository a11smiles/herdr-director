"""refill(): choose and dispatch a replacement for a stopped worker, then record the replacement receipt."""
import unittest
from unittest.mock import Mock

from kit.runtime import refill as refill_module
from kit.runtime.broker import CapacityFull
from kit.runtime.dispatch import Refused
from kit.runtime.journal import Conflict
from test_effects import MemoryStore

OWNER = dict(machine="m", terminal="d")


class Channel:
    def __init__(self, store, choices, dispatch_status="settled", capacity=None):
        self.store, self.cfg = store, dict(project="o/r")
        self.broker = Mock(capacity=capacity)
        self.selected = []
        self.choices = list(choices)
        self.dispatched = []
        self.status = dispatch_status
        self.split = Mock()
        self.on = True

    def enabled(self):
        return self.on

    def select(self, *args, **kw):
        self.selected.append((args, kw))
        return self.choices.pop(0)

    def dispatch(self, area, request, state):
        self.dispatched.append(request)
        return dict(status=self.status, id="rcpt-2")

    def split_task(self, *args):
        return self.split(*args)


class RefillTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore()
        self.store.state.update(owner=OWNER, tasks={}, workerRefills={"r1": dict(next="select-replacement", issue=3)})

    def run_refill(self, channel, owner=OWNER, epoch=1):
        return refill_module.refill(channel, "area", "r1", owner, epoch)

    def row(self):
        return self.store.state["workerRefills"]["r1"]

    def test_a_replacement_is_selected_dispatched_and_its_receipt_recorded_once(self):
        channel = Channel(self.store, [dict(next="dispatch", issue=9)])
        self.run_refill(channel)
        self.assertEqual(channel.dispatched[0]["issue"], 9)
        self.assertEqual((self.row()["next"], self.row()["replacement"], self.row()["replacementReceipt"]),
                         ("replacement-dispatched", 9, "rcpt-2"))
        # the dependency leaves of the stopped worker are preferred, excluding its own issue
        self.store.state["workerRefills"]["r1"] = dict(next="select-replacement", issue=3,
                                                      dependencies=dict(leaves=[3, 4]))
        channel = Channel(self.store, [dict(next="no-eligible-task"), dict(next="dispatch", issue=5)])
        self.run_refill(channel)
        self.assertEqual(channel.selected[0][1]["eligible"], {4})
        self.assertNotIn("eligible", channel.selected[1][1])
        self.assertEqual(self.row()["replacement"], 5)
        # a task delivered by a split is chosen before any new selection
        self.store.state["workerRefills"]["r1"] = dict(next="select-replacement", issue=3)
        self.store.state["tasks"] = {"6": dict(stage="await-split-delivery", splitDelivery=dict(receipt="s", targets=[]))}
        channel = Channel(self.store, [])
        channel.split.return_value = dict(next="dispatch", issue=6)
        self.run_refill(channel)
        self.assertEqual((channel.selected, self.row()["replacement"]), ([], 6))

    def test_nothing_is_dispatched_when_selection_is_paused_full_or_no_longer_current(self):
        for name, mutate, channel in (
                ("no choice", None, Channel(self.store, [dict(next="wait")])),
                ("paused", lambda: self.store.state.update(taskIntakePaused=True), Channel(self.store, [])),
                ("disabled", None, None),
                ("other owner", lambda: self.store.state.update(owner=dict(machine="x")), Channel(self.store, [])),
                ("handled", lambda: self.row().update(next="replacement-dispatched"), Channel(self.store, [])),
                ("full", None, Channel(self.store, [], capacity=Mock(side_effect=CapacityFull("cap"))))):
            with self.subTest(name):
                self.store.state["workerRefills"]["r1"] = dict(next="select-replacement", issue=3)
                self.store.state["owner"] = OWNER
                self.store.state["taskIntakePaused"] = False
                if mutate:
                    mutate()
                if channel is None:
                    channel = Channel(self.store, [])
                    channel.on = False
                self.run_refill(channel)
                self.assertEqual(channel.dispatched, [])
                self.assertNotIn("replacement", self.row())
        with self.assertRaisesRegex(Refused, "invalid owner epoch"):
            self.run_refill(Channel(self.store, []), epoch=7)

    def test_a_reserved_delivery_is_observed_again_and_a_lost_journal_race_is_reconciled(self):
        channel = Channel(self.store, [dict(next="dispatch", issue=9)], dispatch_status="reserved")
        self.run_refill(channel)
        self.assertEqual(self.row()["selectedIssue"], 9)
        self.assertEqual(self.row()["next"], "select-replacement")
        # the next pass reuses the persisted selection instead of choosing again
        channel = Channel(self.store, [])
        self.run_refill(channel)
        self.assertEqual(channel.dispatched[0]["issue"], 9)
        self.assertEqual(self.row()["next"], "replacement-dispatched")
        # a journal that never accepts the final write reports reconciliation
        self.row().update(next="select-replacement", selectedIssue=9)
        busy = Channel(self.store, [])
        real = self.store.append
        calls = []

        def append(base, state):
            calls.append(base)
            raise Conflict()
        self.store.append = append
        with self.assertRaisesRegex(Conflict, "awaits reconciliation"):
            self.run_refill(busy)
        self.assertEqual(len(calls), 8)
        self.store.append = real
