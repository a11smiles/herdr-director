"""Hand-offs between turns: a correction the process can send is sent, a Task that moved is checked at once, and a long wait
between a settled turn and the next acknowledged one is said with its cause."""
import io
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from kit.runtime import handoff_gap, issue_team, seat_yield


class SentCorrectionTests(unittest.TestCase):
    def test_the_correction_of_a_rejected_head_is_a_dispatch_the_process_sends_for_an_idle_lead(self):
        status = dict(stage="development", role="developer", nextAction=dict(next="dispatch-verified-correction", stage="conformance"))
        step = "dispatch-verified-correction: the review rejected the head"
        self.assertEqual(issue_team.sent_role(status, step), "developer", "measured: four leads idled 15 minutes each on it")
        self.assertIsNone(issue_team.sent_role(dict(status, stage="conformance"), step), "not at development: the lead's to read")


class MinuteCheckTests(unittest.TestCase):
    def run_check(self, channel, lead, mark, calls):
        state = dict(epoch=1, actions={})
        with patch.object(seat_yield, "mark", return_value=mark), \
                patch("kit.runtime.kit_refresh.replace_stale_lead", return_value=False), \
                patch.object(issue_team, "retry_unstarted_launch", return_value=False), \
                patch.object(issue_team, "send_waiting_dispatch", return_value=False), \
                patch.object(issue_team, "send_owed_dispatch", side_effect=lambda *a, **k: calls.append(mark) or False), \
                patch.object(seat_yield, "yield_idle_seat", return_value=False), \
                patch.object(issue_team, "remind_idle_lead", return_value=False), \
                patch("kit.runtime.read_faults.clear"):
            issue_team._idle_check(channel, None, state, lead)

    def test_a_task_that_moved_is_checked_in_the_same_pass_and_one_that_did_not_waits_its_minute(self):
        channel = SimpleNamespace(cfg={}, enabled=lambda: True)
        lead = dict(id="lead", issue=7)
        calls = []
        self.run_check(channel, lead, "a", calls)
        self.run_check(channel, lead, "a", calls)
        self.assertEqual(calls, ["a"], "nothing moved: the minute is the pace")
        self.run_check(channel, lead, "b", calls)
        self.assertEqual(calls, ["a", "b"], "a worker's turn settled: the owed dispatch is not left for the next minute")


def turn(identity, role, stage, **stamps):
    return dict(id=identity, issue=7, coachingRole=role, stage=stage, status="settled", **stamps)


class GapLineTests(unittest.TestCase):
    def state(self, **task):
        prior = turn("dev", "developer", "development", reservedAt=1000, acknowledgedAt=1030, settledAt=1200)
        later = turn("qa", "codex-qa-analyst", "qa", reservedAt=3000, sendClaimedAt=3010, acknowledgedAt=3070)
        return dict(actions=dict(dev=prior, qa=later), tasks={"7": task}), later

    def test_a_wait_over_five_minutes_names_its_longest_part_and_the_yielded_seat_behind_it(self):
        state, later = self.state(seatYields=[dict(at=1300, kind="process", reason="yielded its seat after 2 idle minutes: the process publishes this Task's pull request")])
        line = handoff_gap.gap_line(state, later)
        self.assertIn("Hand-off gap of #7: 31.2 min from the developer development turn settled to the codex-qa-analyst qa turn acknowledged", line)
        self.assertIn("30.0 min before the turn was reserved", line)
        self.assertIn("the lead yielded its seat at 00:21:40Z: the next move was the process's own", line)
        self.assertIn("the process publishes this Task's pull request", line)

    def test_a_wait_after_a_completion_turn_names_the_process_steps_that_held_it_not_a_seated_lead(self):
        # #345's shape: the architect's completion turn settled, the lead gave its seat up, and the process published the pull
        # request and measured its completion (no yield row stands in the record by the time the next turn is reserved).
        prior = turn("done", "application-architect", "completion", reservedAt=100, acknowledgedAt=130, settledAt=1000)
        later = turn("sec", "codex-reviewer", "security", reservedAt=4440, sendClaimedAt=4446, acknowledgedAt=4580)
        state = dict(actions=dict(done=prior, sec=later), tasks={"7": dict(stage="verify-task-completion")})
        line = handoff_gap.gap_line(state, later)
        self.assertNotIn("its lead was seated", line)
        self.assertIn("the process owned the steps between the two turns", line)
        for step in ("publish-task-pr", "verify-task-completion"):
            self.assertIn(step, line)
        self.assertIn("waited for its turn in the process lane", line)

    def test_a_wait_is_named_from_the_steps_the_process_lane_recorded_with_their_times(self):
        prior = turn("done", "application-architect", "completion", reservedAt=100, acknowledgedAt=130, settledAt=1000)
        later = turn("sec", "codex-reviewer", "security", reservedAt=4440, sendClaimedAt=4446, acknowledgedAt=4580)
        log = [dict(stage="publish-task-pr", begun=1100, ended=1700, waited=0, said="published PR #836"),
               dict(stage="verify-task-completion", begun=1800, ended=3900, waited=40, said="completion measured")]
        state = dict(actions=dict(done=prior, sec=later), tasks={"7": dict(stage="verify-task-completion", processLog=log)})
        line = handoff_gap.gap_line(state, later)
        self.assertIn("publish-task-pr 10.0 min", line)
        self.assertIn("verify-task-completion 35.0 min (40 s of it waiting for the pull request's lock)", line)
        self.assertIn("the longest of them verify-task-completion", line)
        self.assertIn("between the steps", line)
        self.assertNotIn("lead was seated", line)

    def test_a_quick_hand_off_and_a_turn_with_nothing_before_it_say_nothing_and_a_seated_lead_is_named(self):
        state, later = self.state()
        self.assertIsNone(handoff_gap.gap_line(state, dict(later, reservedAt=1300, sendClaimedAt=1310, acknowledgedAt=1400)))
        self.assertIsNone(handoff_gap.gap_line(dict(actions=dict(qa=later), tasks={}), later))
        self.assertIn("its lead was seated", handoff_gap.gap_line(state, later))

    def test_the_line_is_printed_once_for_the_turn_and_never_raises(self):
        state, later = self.state()
        out = io.StringIO()
        store = SimpleNamespace(read=lambda: (1, state))
        self.assertIn("Hand-off gap of #7", handoff_gap.say(store, "qa", out=out))
        self.assertIn("Hand-off gap of #7", out.getvalue())
        self.assertIsNone(handoff_gap.say(SimpleNamespace(read=lambda: 1 / 0), "qa", out=out))


if __name__ == "__main__":
    unittest.main()
