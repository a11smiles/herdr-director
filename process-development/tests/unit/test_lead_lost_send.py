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
