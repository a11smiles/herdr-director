"""Only a Task that is owed a team step queues for a seat, and a slot is kept only for a blocker that can take one."""
import unittest

from kit.runtime import director
from kit.runtime.broker import CapacityFull

HEAD = "b" * 40


def waiting(stage, **extra):
    return dict(stage=stage, slotEpoch=3, slotWait=100, active=None, scope_evidence="e", iterationStart="2026-01-01", **extra)


def project():
    """Nothing is seated. #123 is verified complete and waits for its train, #456 is at the process's publication, and #321 waits on
    #654, which is held for the Governor: none of them has a step a team can take."""
    published = dict(pr=900, head=HEAD)
    return dict(project="p", epoch=3, owner={}, landedTasks={}, stages={}, slotLent={}, issueTeams={}, actions={},
                tasks={"123": waiting("verify-task-completion", publication=published, completionCheck=dict(head=HEAD, next="complete", pr=900)),
                       "456": waiting("publish-task-pr", publication=published),
                       "654": dict(stage="owner-decision", slotEpoch=3, active=None, ownerDecision=dict(governor="stop", defect=True)),
                       "321": dict(stage="owner-decision", slotEpoch=3, active=None, ownerDecision=dict(waitsOnTasks=[654], question="q"))})


def queue(state):
    return director.slot_queue(state, 1000)


def kept(state):
    return director.kept_slots(state, set())


def named(state):
    return director.seat_holders(state, set(), 3)


def refused(state, issue=None, cap=3):
    try:
        director.require_slot(state, director.occupied_issues(state, set()), cap, issue)
    except CapacityFull as error:
        return str(error)


class OwedStepTests(unittest.TestCase):
    def test_a_task_with_nothing_for_a_team_to_take_is_not_queued_and_selection_runs(self):
        state = project()
        self.assertEqual((queue(state), kept(state)), ([], {}))
        self.assertIsNone(refused(state))
        self.assertEqual(named(state), [])

    def test_a_queued_task_that_is_owed_a_team_step_still_goes_before_selection(self):
        state = project()
        state["tasks"]["789"] = waiting("development", correction="c")
        state["tasks"]["234"] = waiting("development", correction="c")
        state["tasks"]["567"] = waiting("development", correction="c")
        self.assertEqual(queue(state), [234, 567, 789])
        self.assertEqual(refused(state), "project issue cap reached")
        self.assertEqual(len(named(state)), 3)
        # A step arriving for #123 (a review comment returns it to development) queues it again.
        state["tasks"]["123"]["stage"] = "development"
        self.assertIn(123, queue(state))


class AskingTests(unittest.TestCase):
    def test_a_lead_that_asks_is_not_refused_for_a_recorded_hold_so_a_stale_hold_can_lift(self):
        from kit.runtime import seat_yield
        state = project()
        state["tasks"]["789"] = waiting("development", correction="c", dispatchWait=dict(kind="gate", reason="owner direction holds", at="dispatch", since=1))
        self.assertIn("owner direction holds", seat_yield.no_team_reason(state, 789))
        self.assertIsNone(seat_yield.no_team_reason(state, 789, asking=True))
        # What is no team's at all stays refused for a lead.
        self.assertIn("waits for its train", seat_yield.no_team_reason(state, 123, asking=True))


if __name__ == "__main__":
    unittest.main()
