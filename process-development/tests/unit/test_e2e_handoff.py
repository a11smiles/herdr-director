"""End to end: the hand-off line and the role of a step a lead owes (runtime/handoff_gap.py say, runtime/issue_team.py sent_role),
over a real journal store. The lead sessions themselves (Herdr terminals) cannot be stubbed here: only the record is."""
import io
import unittest

from kit.runtime import handoff_gap, issue_team
from tests.e2e_project import E2E


class Handoff(E2E):
    def turns(self, wait):
        self.store.state["actions"].update(
            first=dict(id="first", issue=5, stage="plan", settledAt=1000),
            second=dict(id="second", issue=5, stage="development", reservedAt=1000 + wait - 20, sendClaimedAt=1000 + wait - 10,
                        acknowledgedAt=1000 + wait))
        self.store.state["tasks"]["5"] = dict(seatYields=[dict(at=1002, kind="owed", reason="the lead left the dispatch")])

    def test_a_long_hand_off_is_said_once_from_the_journal_with_what_the_task_waited_on_and_a_short_one_is_silent(self):
        self.turns(700)
        out = io.StringIO()
        line = handoff_gap.say(self.store, "second", out=out)
        self.assertIn("Hand-off gap of #5: 11.7 min", line)
        self.assertIn("its lead left a step undone and the Task queued for a seat again", line)
        self.assertEqual(out.getvalue().strip(), line)
        self.turns(200)
        self.assertIsNone(handoff_gap.say(self.store, "second", out=io.StringIO()))
        self.assertIsNone(handoff_gap.say(self.store, "missing", out=io.StringIO()))      # never raises
        self.assertEqual(self.writes(), [])

    def test_the_steps_with_a_role_the_process_sends_itself_and_the_ones_it_leaves_to_the_lead(self):
        for kind, status, role in (("dispatch-role", dict(nextAction=dict(next="dispatch-role", role="qa")), "qa"),
                                   ("dispatch-verified-correction", dict(stage="development", role="developer",
                                                                         nextAction=dict(next="dispatch-verified-correction")), "developer"),
                                   ("dispatch-approved-candidate", dict(stage="qa", role="qa",
                                                                        nextAction=dict(next="dispatch-approved-candidate", stage="qa")), "qa"),
                                   ("resolve-existing-pr-gates", dict(stage="security", role="security",
                                                                      nextAction=dict(next="resolve-existing-pr-gates")), "security")):
            with self.subTest(kind):
                self.assertEqual(issue_team.sent_role(status, kind), role)
        self.assertIsNone(issue_team.sent_role(dict(nextAction=dict(next="decide-risk")), "decide-risk"))
        self.assertIsNone(issue_team.sent_role(dict(stage="qa", role="qa", nextAction=dict(next="dispatch-approved-candidate", stage="plan")),
                                               "dispatch-approved-candidate"))


if __name__ == "__main__":
    unittest.main()
