import unittest
from kit.runtime.director import claim, available_slots, open_session, retire
from test_effects import MemoryStore
from kit.runtime.dispatch import new_state, reserve, acknowledge, settle, Refused


class DirectorTests(unittest.TestCase):
    def test_lost_director_reply_requires_readback_and_never_launches_a_second(self):
        db = MemoryStore()
        calls = []
        def lost(receipt):
            calls.append(receipt)
            raise ConnectionError("reply was lost")
        with self.assertRaises(ConnectionError):
            open_session(db,"mac",lost,lambda _:None)
        waiting = open_session(db,"mac",lost,lambda _:None)
        with self.assertRaises(Refused):
            claim(db.read()[1],"other","t4")
        self.assertEqual(waiting["state"],"reserved")
        self.assertEqual(open_session(db,"other",lost,lambda _:"t4"),waiting)
        self.assertEqual(open_session(db,"mac",lost,lambda _:"t2")["terminal"],"t2")
        tip, state = db.read()
        claim(state,"mac","t2")
        db.append(tip,state)
        self.assertEqual(open_session(db,"mac",lost,lambda _:None)["state"],"owned")
        self.assertEqual(len(calls),1)
    def test_retirement_fences_outgoing_actor_until_designated_successor_claims(self):
        state = new_state("p")
        claim(state, "old", "t1")
        retire(state, "old", "t1", "new")
        for epoch in (1, 2):
            with self.assertRaises(Refused):
                reserve(state, 1, "qa", "send", epoch)
        with self.assertRaises(Refused):
            claim(state, "third", "t2")
        self.assertEqual(claim(state, "new", "t2"), 3)
        reserve(state, 1, "qa", "send", 3)

    def test_retirement_preserves_pending_job_and_worker(self):
        state = new_state("p")
        claim(state, "old", "t1")
        state["jobs"] = {"slot": {"state": "reserved"}}
        with self.assertRaises(Refused):
            retire(state, "old", "t1", "new")
        state["jobs"]["slot"]["state"] = "complete"
        reserve(state, 1, "plan", "send", 1)
        with self.assertRaises(Refused):
            retire(state, "old", "t1", "new")
        self.assertEqual(state["epoch"], 1)

    def test_successor_can_record_an_acknowledged_workers_result(self):
        s = new_state("sample")
        claim(s, "m1", "t1")
        action = reserve(s, 12, "qa", "initial review", 1)
        acknowledge(s, action["id"], 1, "t3")
        retire(s, "m1", "t1", "m2")
        claim(s, "m2", "t2")
        with self.assertRaises(Refused):
            settle(s, action["id"], 1, "approved")
        settle(s, action["id"], 3, "approved")
        self.assertEqual(action["disposition"], "approved")

    def test_start_twice_and_fence_prior_owner(self):
        s = new_state("sample")
        self.assertEqual(claim(s, "m1", "t1"), 1)
        self.assertEqual(claim(s, "m1", "t1"), 1)
        with self.assertRaises(Refused):
            claim(s, "m2", "t2")
        retire(s, "m1", "t1", "m2")
        self.assertEqual(claim(s, "m2", "t2"), 3)

    def test_uncertain_action_prevents_takeover(self):
        s = new_state("sample")
        claim(s, "m", "t")
        reserve(s, 1, "plan", "why", 1)
        with self.assertRaises(Refused):
            retire(s, "m", "t", "b")

    def test_parked_and_pending_sessions_count(self):
        self.assertEqual(
            available_slots(["waiting", "live"], ["live", "pending"], 3), 0
        )
        self.assertEqual(available_slots([], ["pending"], 3), 2)
        with self.assertRaises(Refused):
            available_slots([], [], False)
