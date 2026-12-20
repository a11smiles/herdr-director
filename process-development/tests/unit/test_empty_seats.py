"""A seat is counted only for a Task that has a lead or needs one; every seat selection counts is named."""
import unittest
from types import SimpleNamespace

from unittest.mock import patch

from kit.runtime import director, seat_yield
from kit.runtime.admission import LaunchHeld
from kit.runtime.broker import CapacityFull

def held_by(state, live, now):
    from kit.runtime import seats as definition
    return definition.holders(state, live, now)


def queue_of(state, now):
    from kit.runtime import foresee as reading
    return reading.standing(state, 123 if 'empty' in __file__ else 7, now, None)[0]


HEAD = "a" * 40


def project():
    """#123 waits at completion with its lead replaced and refused; #456 and #789 work with their leads running."""
    published = dict(pr=900, head=HEAD)
    return dict(project="p", epoch=3, owner={}, landedTasks={}, stages={}, slotLent={},
                issueTeams={"123": "l123", "456": "l456", "789": "l789"},
                tasks={"123": dict(stage="verify-task-completion", slotEpoch=3, active=None, scope_evidence="e", publication=published,
                                   completionCheck=dict(head=HEAD, next="await-task-checks", pr=900)),
                       "456": dict(stage="development", slotEpoch=3, active="a", scope_evidence="e"),
                       "789": dict(stage="qa", slotEpoch=3, active="a", scope_evidence="e")},
                actions={"l123": dict(id="l123", issue=123, stage="issue-team", epoch=3, status="settled", disposition="interrupted",
                                      terminal="t1"),
                         "l456": dict(id="l456", issue=456, stage="issue-team", epoch=3, status="acknowledged", terminal="t2"),
                         "l789": dict(id="l789", issue=789, stage="issue-team", epoch=3, status="acknowledged", terminal="t3")})


def seats(state, terminals=("t2", "t3")):
    return director.occupied_issues(state, set(terminals))


def names(state, cap=3):
    return director.seat_holders(state, {"t2", "t3"}, cap)


def refused(state, cap=3):
    try:
        director.require_slot(state, seats(state), cap, None)
    except CapacityFull as error:
        return str(error)


class EmptySeatTests(unittest.TestCase):
    def test_a_task_whose_next_step_is_the_process_s_holds_no_seat_and_one_that_needs_a_lead_does(self):
        state = project()
        self.assertEqual(seats(state), {456, 789})
        state["tasks"]["123"]["completionCheck"]["next"] = "review-task-security"
        self.assertEqual(seats(state), {123, 456, 789})

    def test_a_task_at_the_process_s_publication_and_a_requirement_review_hold_no_seat(self):
        state = project()
        state["tasks"]["123"].update(stage="publish-task-pr", completionCheck=None)
        self.assertEqual(seats(state), {456, 789})
        # #131 is a Requirement, no Task: its review turn is out in a terminal beside the teams.
        state["actions"]["r131"] = dict(id="r131", issue=131, stage="requirement-review", epoch=3, status="acknowledged", terminal="t4")
        self.assertEqual(seats(state, ("t2", "t3", "t4")), {456, 789})

    def test_a_task_that_needs_a_lead_none_is_launched_for_gives_the_seat_back_after_the_launch_grace_and_queues(self):
        from kit.runtime import seats as definition
        state = project()
        state["tasks"]["123"].update(completionCheck=dict(next="review-task-security", head=HEAD, pr=900), slotAt=1000)
        self.assertEqual(held_by(state, {"t2", "t3"}, 1000 + definition.LAUNCH_GRACE).get(123), "lead launching")
        self.assertNotIn(123, held_by(state, {"t2", "t3"}, 1001 + definition.LAUNCH_GRACE), "the launch is not counted after its grace")
        definition.release(state, 123, 1001 + definition.LAUNCH_GRACE, ("process", "it has no lead and no launch on its way"))
        self.assertEqual((seats(state), state["tasks"]["123"]["slotWait"], state["tasks"]["123"]["slotResumed"]),
                         ({456, 789}, 1001 + definition.LAUNCH_GRACE, True))
        self.assertEqual(queue_of(state, 5000), "queued", "it keeps its place and is seated in its turn")

    def test_the_selection_line_names_every_seat_it_counts(self):
        state = project()
        state["tasks"]["123"]["completionCheck"]["next"] = "review-task-security"
        state["tasks"]["123"]["slotWait"] = 50
        # Two Tasks work, one waits in the queue for the third seat: selection leaves it alone and names all three.
        rows = names(state)
        self.assertEqual(len(rows), 3)
        self.assertTrue(rows[2].startswith("#123 waits in the slot queue"))
        self.assertEqual(refused(state), "project issue cap reached")
        # With every seat worked, the names are the occupants and nothing is added.
        state["tasks"]["321"] = dict(stage="plan", slotEpoch=3, active="a", scope_evidence="e")
        self.assertEqual(len(names(state)), 3)


def waits(state, status, error=None):
    """Why the Task of #123, whose lead is running, has no step a team can take now, with the team service naming `status`."""
    from kit.runtime import seats as definition
    state["actions"]["l123"].update(status="acknowledged", disposition=None)
    with patch("kit.runtime.issue_team.team_status", return_value=status), \
            patch("kit.runtime.director_channel.dispatch_error", return_value=error):
        return definition.admission_wait(SimpleNamespace(cfg=dict(targets=dict(plan={}))), state, 123)


class InvariantTests(unittest.TestCase):
    def test_the_seats_counted_are_the_leads_that_run_and_selection_goes_ahead_while_one_is_free(self):
        state = project()
        # Only #456 and #789 have a lead session; #123 is the process's, so two seats are counted and one is free.
        self.assertEqual((len(seats(state)), len(names(state))), (2, 2))
        self.assertIsNone(refused(state, 3))
        self.assertEqual(refused(state, 2), "project issue cap reached")


class IdleSeatTests(unittest.TestCase):
    def test_a_lead_whose_next_move_is_the_process_s_or_a_gate_outside_the_team_holds_no_seat_at_once(self):
        process = waits(project(), dict(nextAction=dict(next="await-task-start"), stage="development", role="developer"))
        self.assertEqual(process["cause"], "held")
        gate = waits(project(), dict(nextAction=None, role="architect", stage="plan"), LaunchHeld("open blocking Questions: #791"))
        self.assertEqual(gate["cause"], "refused")
        self.assertIsNone(waits(project(), dict(nextAction=dict(next="dispatch-development"), stage="development", role="developer")))


if __name__ == "__main__":
    unittest.main()
