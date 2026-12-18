"""The start loop hands each Task out once: a Task whose lead is launched is left alone on every later pass."""
import unittest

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

    def test_passes_beside_a_launched_lead_never_hand_its_task_out_again(self):
        self.seat(12, "lead12")
        for now in (100, 160, 220):
            self.store.state.get("directorBootstrap", {}).update(wakeAt=0)
            cycle = self.start(clock=lambda: now, wake=True)
            self.assertEqual(cycle["action"], dict(next="no-eligible-task"))
        self.channel.dispatch.assert_not_called()
        # a start whose result was lost still finds the worker it launched, and is due at once
        self.store.state["directorBootstrap"] = dict(epoch=1, cycle=9, pendingIssue=12, dispatchOrigin="o")
        recovered = self.start(clock=lambda: 300)
        self.assertEqual((recovered["action"]["receipt"], recovered["wakeAt"]), ("lead12", 300))


if __name__ == "__main__":
    unittest.main()
