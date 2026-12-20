"""Selection never ends on a pick that cannot start: it is passed over in the same pass and the next candidate is tried."""
import io
from contextlib import redirect_stderr
from unittest.mock import Mock

from kit.runtime import bootstrap
from kit.runtime.admission import LaunchHeld
from kit.runtime.dispatch import Refused
from test_bootstrap_branches import BootstrapFixture


class PassOverTests(BootstrapFixture):
    def held_dispatch(self, held):
        def dispatch(area, packet, state):
            if packet["issue"] in held:
                raise held[packet["issue"]]
            return dict(id="a" * 64, stage="refinement")
        self.channel.dispatch.side_effect = dispatch

    def test_a_pick_the_machine_holds_is_passed_over_and_the_next_candidate_is_dispatched(self):
        self.channel.select.side_effect = [dict(next="dispatch", issue=123), dict(next="dispatch", issue=456)]
        self.held_dispatch({123: LaunchHeld("Task #123 requires correct-task-readiness")})
        with redirect_stderr(io.StringIO()) as said:
            cycle = self.start()
        self.assertEqual((cycle["action"]["next"], cycle["action"]["issue"]), ("dispatched", 456))
        self.assertIn(123, self.channel.select.call_args_list[1].args[1])
        self.assertIn("Task #123 passed over", said.getvalue())
        self.assertNotIn("pendingIssue", cycle)

    def test_a_stuck_pending_pick_no_longer_keeps_selection_from_seating_the_queue_head(self):
        self.store.state["directorBootstrap"] = dict(epoch=1, cycle=4, pendingIssue=123, dispatchOrigin="o")
        self.held_dispatch({123: Refused("the pull request takes no seat: the Task is at owner-decision, which no team works")})
        self.channel.select.return_value = dict(next="dispatched", issue=456, receipt="b" * 64, stage="refinement")
        cycle = self.start()
        self.assertEqual((cycle["action"]["next"], cycle["action"]["issue"]), ("dispatched", 456))
        self.assertIn(123, self.channel.select.call_args.args[1])

    def test_when_no_candidate_can_start_the_pass_ends_on_selection_s_own_answer_and_forgets_the_pick(self):
        self.store.state["directorBootstrap"] = dict(epoch=1, cycle=4, pendingIssue=789, dispatchOrigin="o")
        self.held_dispatch({789: LaunchHeld("busy")})
        self.channel.select.return_value = dict(next="correct-task-readiness", items=[])
        cycle = self.start()
        self.assertEqual(cycle["action"]["next"], "correct-task-readiness")
        self.assertNotIn("pendingIssue", cycle)


class NotePassedOverTests(BootstrapFixture):
    def test_a_passed_over_pick_is_said_once_for_each_reason(self):
        bootstrap._PASSED_OVER.clear()
        with redirect_stderr(io.StringIO()) as said:
            for _ in range(2):
                bootstrap.note_passed_over(123, LaunchHeld("busy"))
        self.assertEqual(said.getvalue().count("passed over"), 1)
