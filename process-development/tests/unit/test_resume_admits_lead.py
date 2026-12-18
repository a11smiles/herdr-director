"""An owner's resume answer hands the parked Task to the team service, which admits a new lead for it."""
import unittest
from unittest.mock import Mock, patch

from kit.runtime import issue_team, owner_stop
from test_spent_stage import spent


def channel_store(state):
    store = Mock()
    store.read.side_effect = lambda: (1, state)
    return store


class ResumeAdmitsLeadTests(unittest.TestCase):
    def test_a_resumed_task_gets_a_new_lead_from_the_next_team_pass(self):
        state = spent()
        task = state["tasks"]["7"]
        task.update(scope_evidence="e", slotEpoch=1)
        old = "a" * 64
        state["actions"][old] = dict(state["actions"].pop("lead"), id=old)
        state["issueTeams"]["7"] = old
        # A stop with no recorded review finding is the owner's to answer; one with a finding goes to the Governor.
        state["actions"]["c1"].pop("finding")
        with patch("kit.runtime.director_channel.correction_for_head", return_value=dict(id="c1")):
            owner_stop.advance({}, channel_store(state), None, state, lambda: True, post=Mock(), ask=Mock())
        self.assertEqual((task["stage"], state["actions"][old]["disposition"]), ("owner-decision", "owner-decision"))
        channel = Mock(cfg=dict(machine="m", project="r", targets={}, witness="/nonexistent/head", checkoutRoot="/nonexistent"), mailbox_jobs={})
        channel.enabled.return_value = True
        channel.store.read.side_effect = lambda: (1, state)
        channel.broker.capacity = lambda: (3, set())
        channel.broker.check_iteration = None
        # parked: no lead is serviced
        issue_team.service(channel)
        channel.mailboxes.submit.assert_not_called()
        owner_stop.apply(state, dict(issue=7), dict(action="owner-stop/c1", options=[owner_stop.RESUME, owner_stop.HOLD]),
                         task, owner_stop.RESUME)
        self.assertEqual((task["stage"], state["actions"][old]["disposition"]), ("conformance", "interrupted"))
        # resumed: the next pass services the released lead, which is replaced through the normal admission
        issue_team.service(channel)
        job, _, _, lead = channel.mailboxes.submit.call_args.args
        self.assertEqual((job, lead["id"]), (issue_team.service_lead, old))
        self.assertTrue(issue_team.reconcile_lead_exit(channel, state, lead))
        channel.assign_team.assert_called_once_with(7, state)
        # the replacement is a new assignment, not the released one
        team = Mock(cfg=channel.cfg, store=channel.store, team_transport=Mock(return_value="t9"))
        team.enabled.return_value = True
        team.broker.capacity = lambda: (3, set())
        team.broker.check_iteration = None
        with patch("kit.runtime.issue_team.deliver", side_effect=lambda store, issue, stage, cause, epoch, send, admit:
                   admit(state, issue, stage, cause, epoch)):
            new = issue_team.assign(team, 7, state)
        self.assertNotEqual(new["id"], old)
        self.assertEqual((new["status"], state["issueTeams"]["7"]), ("reserved", new["id"]))
        # its first step is the correction the park was waiting on, with turns to spend on it
        self.assertEqual((task["ownerTurns"], task["stage"]), (dict(development=5), "conformance"))


if __name__ == "__main__":
    unittest.main()
