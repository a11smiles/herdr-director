import unittest

from kit.runtime.bootstrap import finish_handoff
from test_effects import MemoryStore


class HandoffReceiptTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore()
        self.owner = {"machine": "host", "terminal": "t1"}
        self.claim = {"until": 60}
        self.store.state.update(owner=self.owner, directorHandoffs={"1": {"qa": self.claim}})

    def test_finished_issue_keeps_its_completion_when_a_delayed_wakeup_returns(self):
        self.store.state["directorHandoffs"]["1"]["qa"] = "already-finished"
        finish_handoff(self.store, self.owner, 1, "qa", self.claim, True)
        self.assertEqual(self.store.state["directorHandoffs"]["1"]["qa"], "already-finished")
        self.assertEqual(self.store.tip, 0)

    def test_previous_director_cannot_record_delivery_after_ownership_changes(self):
        self.store.state.update(owner={"machine": "new", "terminal": "t2"}, epoch=2)
        finish_handoff(self.store, self.owner, 1, "qa", self.claim, True)
        self.assertEqual(self.store.tip, 0)

    def test_failed_send_releases_only_its_own_claim(self):
        self.store.state["directorHandoffs"]["1"]["qa"] = {"until": 120}
        finish_handoff(self.store, self.owner, 1, "qa", self.claim, False)
        self.assertEqual(self.store.tip, 0)
        finish_handoff(self.store, self.owner, 1, "qa", {"until": 120}, False)
        self.assertNotIn("qa", self.store.state["directorHandoffs"]["1"])
