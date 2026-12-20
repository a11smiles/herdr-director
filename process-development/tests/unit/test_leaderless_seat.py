import unittest

from kit.runtime import director, review_wait
from kit.runtime.review_wait import STOOD_DOWN

def held_by(state, live, now):
    from kit.runtime import seats as definition
    return definition.holders(state, live, now)



def project(cap=3):
    """Three seats: #123 finished and was stood down, then went back to its completion check on a moved base; #456 and
    #789 are at work with their leads open."""
    def lead(name, issue, terminal, **more):
        return dict(dict(id=name, issue=issue, stage="issue-team", status="acknowledged", epoch=4, terminal=terminal), **more)
    actions = {"l123": lead("l123", 123, "t1", status="settled", disposition=STOOD_DOWN),
               "l456": lead("l456", 456, "t2"), "l789": lead("l789", 789, "t3")}
    task = lambda stage, **more: dict(dict(stage=stage, slotEpoch=4, scope_evidence="e", active=None), **more)
    return dict(project="o/r", epoch=4, actions=actions, issueTeams={"123": "l123", "456": "l456", "789": "l789"},
                landedTasks={}, stages={},
                tasks={"123": task("verify-task-completion", publication=dict(pr=700, head="h"),
                                   completionCheck=dict(next="review-task-security", head="h", pr=700)),
                       "456": task("development"), "789": task("qa")})


def seated(state, live):
    """The Tasks that hold a team seat, as selection counts them."""
    return director.occupied_issues(state, live)


class Journal:
    def __init__(self, state):
        self.state = state


def write(store, snapshot, enabled, key, task, change):
    change(store.state, store.state["tasks"][key])
    return True


class LeaderlessSeatTests(unittest.TestCase):
    def test_a_stood_down_task_the_process_carries_holds_no_seat_and_selection_is_not_blocked(self):
        state = project()
        live = {"t2", "t3"}
        self.assertEqual(seated(state, live), {456, 789})
        self.assertTrue(len(seated(state, live)) < 3)

    def test_a_lead_that_ended_with_its_ready_or_never_was_leaves_the_same_task_without_a_seat(self):
        for name, change in (("ready", lambda s: s["actions"]["l123"].update(disposition="approved", readyReceipt="r")),
                             ("none", lambda s: (s["actions"].pop("l123"), s["issueTeams"].pop("123"))),
                             ("old epoch", lambda s: s["actions"]["l123"].update(status="acknowledged", epoch=3))):
            with self.subTest(name):
                state = project()
                change(state)
                self.assertEqual(seated(state, {"t2", "t3"}), {456, 789})
        state = project()
        state["actions"]["l123"].update(status="acknowledged")
        self.assertIn(123, seated(state, {"t1", "t2", "t3"}), "a seated lead holds its seat")
        state["actions"]["l123"].update(status="settled", disposition="interrupted")
        self.assertIn(123, seated(state, {"t2", "t3"}), "a lead to replace is a launch on its way")

    def test_a_worker_of_its_own_that_is_still_out_keeps_the_seat_a_ended_turn_does_not(self):
        state = project()
        state["actions"]["sec"] = dict(id="sec", issue=123, stage="security", status="launched", epoch=4, terminal="t9")
        self.assertIn(123, seated(state, {"t2", "t3", "t9"}))
        state["actions"]["sec"].update(status="settled")
        self.assertNotIn(123, seated(state, {"t2", "t3"}))

    def test_a_stood_down_task_that_goes_back_to_a_team_stage_holds_its_seat_again_through_the_queue(self):
        state = project()
        state["tasks"]["123"]["stage"] = "development"
        self.assertFalse(review_wait.process_carried(state, "123"))
        self.assertTrue(review_wait.returned_to_work(state, "123", state["tasks"]["123"]))

    def test_a_registered_task_with_no_lead_and_no_launch_gives_its_seat_back_after_the_launch_grace(self):
        from kit.runtime import seats
        state = project()
        del state["actions"]["l456"], state["issueTeams"]["456"]
        state["tasks"]["456"]["slotAt"] = 1000
        live = {"t3"}
        self.assertEqual(held_by(state, live, 1000 + seats.LAUNCH_GRACE).get(456), "lead launching")
        self.assertNotIn(456, held_by(state, live, 1001 + seats.LAUNCH_GRACE))


