"""R2: a pending pick that stands in a dispatch hold must not keep registered queued Tasks from being started."""
from unittest.mock import patch

from kit.runtime import bootstrap
from kit.runtime.admission import LaunchHeld
from kit.runtime.broker import CapacityFull
from kit.runtime.workflow import begin_task
from test_bootstrap_branches import BootstrapFixture


class PinnedPickTests(BootstrapFixture):
    def test_a_held_pending_pick_is_dropped_and_the_queue_head_is_started_in_the_same_pass(self):
        state = self.store.state
        for issue in (367, 480):
            begin_task(state, issue, ["Deliver"])
            state["tasks"][str(issue)].update(scope_evidence="v", slotEpoch=1, stage="plan", active=None, registrationOrigin="o")
        state["tasks"]["367"]["slotWait"] = 100
        state["tasks"]["480"]["dispatchWait"] = dict(kind="gate", reason="requires resolve-requirement-correction", at="admission",
                                                      since=50, stage="plan", mark="m")
        state["directorBootstrap"] = dict(epoch=1, cycle=4, pendingIssue=480, dispatchOrigin="o", action=dict(next="observe-capacity"),
                                          wakeAt=0)
        def dispatch(area, packet, current):
            if packet["issue"] == 480:
                raise LaunchHeld("requires resolve-requirement-correction")
            return dict(id="a" * 64, stage="refinement")
        self.channel.dispatch.side_effect = dispatch
        self.channel.select.side_effect = CapacityFull("project issue cap reached")   # the free seat is promised to the queue
        with patch.object(bootstrap, "recovery_owns_stage", return_value=False):
            cycle = self.start(wake=True, clock=lambda: 200)
        issues = [call.args[1]["issue"] for call in self.channel.dispatch.call_args_list]
        self.assertIn(367, issues)
        self.assertEqual(cycle["action"].get("issue"), 367)
