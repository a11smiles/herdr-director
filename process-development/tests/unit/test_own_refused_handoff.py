"""A lead whose own assignment is refused is told why, and the turn ends for a ruling when it cannot correct it."""
import hashlib
import unittest

from kit.runtime import issue_team, refused_handoff
from test_refused_handoff import sweep

UNREAD = ("the assignment was settled before it was acknowledged, so the result was not read: run process-worker ack "
          "for this assignment with its grant and outbox, then settle again")
TURN = "5" * 64


def drafted(**row):
    """Task #434 as it stood: its lead drafted the plan in its own session and settled without acknowledging."""
    turn = dict(dict(id=TURN, issue=434, stage="refinement", ordinal=4, status="launched", epoch=3, terminal="t1",
                     plan="p1", previousPlan="p1", architectRequest=dict(lead="lead", selfStage="refinement"),
                     receiptRefusal=dict(reason=UNREAD, count=3)), **row)
    rows = {TURN: turn, "lead": dict(id="lead", issue=434, stage="issue-team", status="acknowledged", epoch=3, terminal="t1")}
    return dict(project="o/r", epoch=3, owner=dict(machine="m", terminal="t0"), actions=rows, issueTeams={"434": "lead"},
                stages={"434/refinement": [TURN]}, tasks={"434": dict(stage="plan", active=TURN, candidatePlan="p1", criteria=["AC1"])})


def told(state, count, at):
    step = issue_team.owed_step_of({}, state, state["actions"][TURN])
    state["actions"]["lead"]["idleReminders"] = dict(step=hashlib.sha256(step.encode()).hexdigest()[:16], count=count, at=at)


class OwnRefusedHandoffTests(unittest.TestCase):
    def test_the_lead_is_told_why_its_own_handoff_was_refused_and_what_to_run(self):
        state = drafted()
        step = issue_team.owed_step_of({}, state, state["actions"][TURN])
        self.assertTrue(step.startswith("resolve-refused-handoff: you handed in your own refinement assignment 555555555555 "
                                        "and the process refused it 3 times: " + UNREAD))
        self.assertIn("/brief.txt", step)
        self.assertIn("no dispatch of the next stage is accepted before that", step)
        self.assertEqual(step, refused_handoff.own_step(state["actions"][TURN]))
        ready = drafted()
        ready["actions"][TURN].pop("receiptRefusal")
        self.assertIn("is ready in this session", issue_team.owed_step_of({}, ready, ready["actions"][TURN]))
        self.assertTrue(refused_handoff.own_turn(state["actions"][TURN], state["actions"]["lead"]))
        self.assertFalse(refused_handoff.own_turn(dict(state["actions"][TURN], terminal="t9"), state["actions"]["lead"]))
        self.assertFalse(refused_handoff.own_turn(dict(terminal="t1"), state["actions"]["lead"]))

    def test_the_turn_stays_with_the_lead_until_it_was_told_twice_and_then_stops_for_a_ruling_with_the_seat_free(self):
        state = drafted()
        self.assertFalse(refused_handoff.beyond_team(state, state["actions"][TURN], 10_000), "not told yet")
        told(state, issue_team.LEAD_REMINDERS, 10_000 - refused_handoff.GRACE + 1)
        self.assertFalse(refused_handoff.beyond_team(state, state["actions"][TURN], 10_000), "the grace period runs")
        told(state, issue_team.LEAD_REMINDERS, 10_000 - refused_handoff.GRACE)
        self.assertTrue(refused_handoff.beyond_team(state, state["actions"][TURN], 10_000))
        said, closed = [], []
        self.assertTrue(sweep(state, said=said, closed=closed))
        turn, task = state["actions"][TURN], state["tasks"]["434"]
        self.assertEqual((turn["status"], turn["disposition"], task["stage"], task["active"], state["actions"]["lead"]["status"]),
                         ("settled", "interrupted", "owner-decision", None, "settled"))
        self.assertEqual(task["ownerDecision"]["governor"], "stop")
        self.assertIn("its seat is free", said[0])


if __name__ == "__main__":
    unittest.main()
