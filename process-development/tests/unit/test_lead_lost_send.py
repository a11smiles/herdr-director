import unittest


class LeadSendClaimedWithNoWorker(unittest.TestCase):
    """R4: a transport error after the lead's send claim (not NotDelivered) leaves the lead send-claimed with no terminal.
    release_lost_send skips stage issue-team, recover_team handles only transport not-sent: nothing ends it."""
    def test_a_lead_whose_send_died_after_the_claim_is_released_for_a_new_send(self):
        import tempfile
        from test_effects import MemoryStore
        from kit.runtime import monitor
        from kit.runtime.dispatch import new_state
        store = MemoryStore()
        store.state = dict(new_state("r"), epoch=1, owner=dict(machine="m", terminal="t0"))
        store.state["tasks"] = {"7": dict(stage="development", active=None, criteria=["Do it."])}
        store.state["actions"]["L"] = dict(id="L", issue=7, stage="issue-team", epoch=1, status="reserved",
                                           transport="send-claimed", sendClaimedAt=1000, ordinal=1)
        store.state["issueTeams"] = {"7": "L"}
        with tempfile.TemporaryDirectory() as root:
            cfg = dict(worktree=root, witness=root + "/head", machine="m", project="r")
            released = monitor.release_lost_send(cfg, store, "L", find=lambda *a: None, clock=lambda: 9000)
        self.assertTrue(released)


class WorkerTurnRecordedAndNeverSent(unittest.TestCase):
    """A broker that ended between the journal write of a turn and its send leaves the turn reserved and not sent, with
    nothing that sends it when the tracker cannot be read for the recovery: it is closed unsent and given again."""
    def build(self, stage, transport, at):
        from test_effects import MemoryStore
        from kit.runtime.dispatch import new_state
        store = MemoryStore()
        store.state = dict(new_state("r"), epoch=1, owner=dict(machine="m", terminal="t0"))
        store.state["tasks"] = {"7": dict(stage=stage, active="W", criteria=["Do it."])}
        store.state["actions"]["W"] = dict(id="W", issue=7, stage=stage, epoch=1, status="reserved", transport=transport,
                                           reservedAt=at, ordinal=1)
        return store

    def release(self, store, now):
        import tempfile
        from kit.runtime import monitor
        with tempfile.TemporaryDirectory() as root:
            cfg = dict(worktree=root, witness=root + "/head", machine="m", project="r")
            return monitor.release_lost_send(cfg, store, "W", find=lambda *a: None, clock=lambda: now)

    def test_an_unsent_turn_is_kept_within_its_grace(self):
        store = self.build("development", "not-sent", 1000)
        self.assertFalse(self.release(store, 1100))
        self.assertEqual(store.state["actions"]["W"]["status"], "reserved")

    def test_an_unsent_turn_past_its_grace_is_settled_not_delivered_and_the_task_is_freed(self):
        store = self.build("qa", "not-sent", 1000)
        self.assertTrue(self.release(store, 2000))
        row = store.state["actions"]["W"]
        self.assertEqual((row["status"], row["disposition"]), ("settled", "not-delivered"))
        self.assertIsNone(store.state["tasks"]["7"]["active"])
