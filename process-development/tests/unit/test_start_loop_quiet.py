"""The start loop hands each Task out once: a launched lead is left alone and a repeated pass waits before the next."""
from unittest.mock import Mock, patch
import unittest

from kit.runtime import bootstrap
from kit.runtime.workflow import begin_task
from test_bootstrap_branches import BootstrapFixture


class QuietStartLoopTests(BootstrapFixture):
    def seat(self, issue, lead):
        state = self.store.state
        begin_task(state, issue, ["Verify the written criterion."])
        state["tasks"][str(issue)].update(scope_evidence="scope")
        state["actions"][lead] = dict(id=lead, issue=issue, stage="issue-team", status="launched", epoch=1,
                                      terminal="t" + str(issue), transport="send-claimed")
        state.setdefault("issueTeams", {})[str(issue)] = lead
        self.broker.capacity.return_value = (3, ["t1", "t" + str(issue)])

    def test_a_task_whose_lead_is_launched_is_passed_by_and_the_next_task_is_selected(self):
        self.seat(12, "lead12")
        self.channel.select.return_value = dict(next="dispatch", issue=22)
        cycle = self.start(clock=lambda: 100)
        self.assertEqual((cycle["action"]["issue"], cycle["wakeAt"]), (22, 100))
        self.channel.select.assert_called_once()
        # a lead that has settled, or one from an earlier epoch, leaves its Task waiting for this pass
        self.store.state["actions"]["lead12"]["status"] = "settled"
        self.store.state["directorBootstrap"]["wakeAt"] = 0
        self.channel.dispatch.return_value = dict(id="b" * 64, stage="issue-team")
        again = self.start(clock=lambda: 101, wake=True)
        self.assertEqual((again["action"]["issue"], again["action"]["receipt"]), (12, "b" * 64))

    def test_a_pass_that_only_finds_its_own_launched_worker_waits_before_looking_again(self):
        self.seat(12, "lead12")
        self.store.state["directorBootstrap"] = dict(epoch=1, cycle=4, pendingIssue=12, dispatchOrigin="o")
        tip = self.store.tip
        cycle = self.start(clock=lambda: 100)
        self.assertEqual((cycle["action"]["receipt"], cycle["wakeAt"]), ("lead12", 100 + bootstrap.REPEAT_WAIT))
        self.channel.dispatch.assert_not_called()
        self.assertEqual(self.store.tip, tip + 1)
        # the serving loop looks again when that wait ends, and writes nothing until then
        with patch("kit.runtime.director_channel.find_director", return_value="t1"):
            self.channel.scheduled_bootstrap(101)
            self.assertEqual((self.channel.boot_future, self.channel.boot_check_at), (None, 100 + bootstrap.REPEAT_WAIT))
            self.channel.scheduled_bootstrap(103)
        self.assertEqual(self.store.tip, tip + 1)


if __name__ == "__main__":
    unittest.main()
