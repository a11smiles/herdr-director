"""A seat is counted only for a Task that has a lead or needs one; every seat selection counts is named."""
import unittest
from types import SimpleNamespace

from unittest.mock import patch

from kit.runtime import director, review_wait, seat_yield
from kit.runtime.admission import LaunchHeld
from kit.runtime.broker import CapacityFull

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


def swept(state, now, seen):
    done = []
    write = lambda store, snap, enabled, key, task, change: change(snap, snap["tasks"][key]) or True
    review_wait.sweep(None, state, lambda: True, write=write, clock=lambda: now, out=done.append, seen=seen,
                      monotonic=lambda: now)
    return done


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

    def test_a_task_that_needs_a_lead_none_is_launched_for_gives_the_seat_back_and_queues(self):
        state, seen = project(), {}
        state["tasks"]["123"]["completionCheck"]["next"] = "review-task-security"
        self.assertEqual(swept(state, 1000, seen), [])
        self.assertEqual(swept(state, 1000 + review_wait.REPLACE_AFTER - 1, seen), [])
        said = swept(state, 1000 + review_wait.REPLACE_AFTER, seen)
        self.assertEqual(len(said), 1)
        self.assertIn("seat is given back", said[0])
        self.assertEqual((seats(state), state["tasks"]["123"]["slotWait"]), ({456, 789}, 1000 + review_wait.REPLACE_AFTER))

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
    """What an idle lead of #123 waits on, with the team service naming `status` as its step."""
    state["actions"]["l123"].update(status="acknowledged", disposition=None)
    with patch("kit.runtime.issue_team.team_status", return_value=status), \
            patch("kit.runtime.director_channel.dispatch_error", return_value=error):
        return seat_yield.process_wait(SimpleNamespace(cfg=dict(targets=dict(plan={}))), state, state["actions"]["l123"])


class InvariantTests(unittest.TestCase):
    def test_the_seats_counted_are_the_leads_that_run_and_selection_goes_ahead_while_one_is_free(self):
        state = project()
        # Only #456 and #789 have a lead session; #123 is the process's, so two seats are counted and one is free.
        self.assertEqual((len(seats(state)), len(names(state))), (2, 2))
        self.assertIsNone(refused(state, 3))
        self.assertEqual(refused(state, 2), "project issue cap reached")


class IdleSeatTests(unittest.TestCase):
    def test_a_lead_whose_next_move_is_the_process_s_or_a_gate_outside_the_team_gives_the_seat_up_at_once(self):
        process = waits(project(), dict(nextAction=dict(next="await-security-launch"), stage="development"))
        self.assertEqual((process["kind"], process["bound"]), ("held", seat_yield.PROCESS_AFTER))
        gate = waits(project(), dict(nextAction=None, role="architect", stage="plan"), LaunchHeld("open blocking Questions: #791"))
        self.assertEqual((gate["kind"], gate["bound"]), ("owed", seat_yield.EXTERNAL_AFTER))
        # An open blocking Question is a gate outside the team: it keeps the seat the longer, still two minutes at most.
        self.assertLessEqual(seat_yield.PROCESS_AFTER, seat_yield.EXTERNAL_AFTER)
        self.assertLessEqual(seat_yield.EXTERNAL_AFTER, 2 * 60)


if __name__ == "__main__":
    unittest.main()
