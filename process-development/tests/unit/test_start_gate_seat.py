"""A Task whose dispatch waits on the project's start of its approved plan holds no seat, whoever the lead was."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from kit.runtime import dispatch_wait, director
from kit.runtime.admission import LaunchHeld
from kit.runtime.stop_rulings import STOP, refused_step
from test_refused_handoff import Store

GATE = "awaiting the project's task-start gate for the approved plan"


def development(since, **extra):
    return dict(stage="development", active=None, slotEpoch=3, approvedPlan="p1", scope_evidence="e", criteria=["c"],
                launchAdmission=dict(requiresStart=True, writeFiles=["a"]),
                dispatchWait=dict(kind="gate", reason=GATE, at="dispatch", since=since, stage="development"), **extra)


def live_shape():
    """#123 waits on the start with its lead replaced and not seated; #456 and #789 work with their leads running."""
    state = dict(project="p", epoch=3, owner={}, landedTasks={}, stages={}, issueTeams={"123": "l123", "456": "l456", "789": "l789"},
                 tasks={"123": development(100),
                        "456": dict(stage="plan", slotEpoch=3, active="a", scope_evidence="e"),
                        "789": dict(stage="qa", slotEpoch=3, active="a", scope_evidence="e")},
                 actions={"l123": dict(id="l123", issue=123, stage="issue-team", epoch=3, status="settled", disposition="interrupted",
                                       terminal="t1"),
                          "l456": dict(id="l456", issue=456, stage="issue-team", epoch=3, status="acknowledged", terminal="t2"),
                          "l789": dict(id="l789", issue=789, stage="issue-team", epoch=3, status="acknowledged", terminal="t3")})
    return state


def channel(state):
    return SimpleNamespace(store=Store(state), enabled=lambda: True, cfg=dict(worktree="/w"), broker=SimpleNamespace())


def seats(state, terminals):
    return director.occupied_issues(state, terminals)


def swept(state, now, error):
    said = []
    with patch("kit.runtime.director_channel.bound_stage", return_value="development"), \
            patch("kit.runtime.director_channel.dispatch_error", return_value=error):
        return dispatch_wait.sweep(channel(state), clock=lambda: now, out=said.append, close=lambda *a: None), said


class StartGateSeatTests(unittest.TestCase):
    def test_a_task_waiting_on_the_start_with_no_lead_seated_takes_no_seat(self):
        state = live_shape()
        # The live record: three seats, one of them counted for the Task whose lead is gone.
        self.assertEqual(seats(dict(state, tasks=dict(state["tasks"], **{"123": {
            k: v for k, v in state["tasks"]["123"].items() if k != "dispatchWait"}})), {"t2", "t3"}), {123, 456, 789})
        self.assertEqual(seats(state, {"t2", "t3"}), {456, 789})
        # Selection and the queue see a free seat; the Task is not in the queue while the hold stands.
        director.require_slot(state, seats(state, {"t2", "t3"}), 3, 999)
        self.assertNotIn("slotWait", state["tasks"]["123"])
        # A seated lead holds no seat either while the hold stands: nothing it could do is admissible, and no idle wait is counted.
        state["actions"]["l123"].update(status="acknowledged", disposition=None)
        self.assertNotIn(123, seats(state, {"t1", "t2", "t3"}))

    def test_the_start_recorded_lifts_the_hold_and_the_task_queues_for_a_seat_it_never_held(self):
        state = live_shape()
        done, said = swept(state, 400, None)
        self.assertEqual(done, [(123, "lift")])
        task = state["tasks"]["123"]
        self.assertNotIn("dispatchWait", task)
        self.assertEqual(task["slotWait"], 400)
        # Over the cap the Task waits its turn behind the working ones instead of taking a fourth seat.
        occupied = seats(state, {"t2", "t3"})
        self.assertEqual(occupied, {456, 789})

    def test_a_start_gate_hold_with_no_lead_that_stands_an_hour_stops_for_the_governor(self):
        state = live_shape()
        self.assertEqual(swept(state, 100 + dispatch_wait.OVERDUE - 1, LaunchHeld(GATE))[0], [])
        done, said = swept(state, 100 + dispatch_wait.OVERDUE, LaunchHeld(GATE))
        self.assertEqual(done, [(123, "escalate")])
        task = state["tasks"]["123"]
        self.assertEqual((task["stage"], task["ownerDecision"]["governor"], refused_step(task["ownerDecision"])),
                         ("owner-decision", STOP, "start"))
        self.assertIn("no lead is seated", task["ownerDecision"]["reason"])
        self.assertIn("Governor", said[0])
        self.assertNotIn(123, seats(state, {"t2", "t3"}))

    def test_a_start_that_was_made_never_stops_the_task_for_a_start_it_has_not_made(self):
        from kit.runtime.broker import CapacityFull
        state = live_shape()
        state["tasks"]["123"]["started"] = dict(plan="p1")
        done, said = swept(state, 100 + dispatch_wait.OVERDUE, CapacityFull("project issue cap reached"))
        self.assertEqual(done, [(123, "lift")])
        task = state["tasks"]["123"]
        self.assertEqual((task["stage"], "dispatchWait" in task, task["slotWait"]), ("development", False, 100 + dispatch_wait.OVERDUE))

    def test_a_start_the_process_is_refused_is_named_by_that_refusal_and_never_ends_in_a_stop(self):
        state = live_shape()
        state["tasks"]["123"]["publicationError"] = dict(stage="development", error="FilesHeld", since=100)
        self.assertEqual(swept(state, 100 + dispatch_wait.OVERDUE, LaunchHeld(GATE))[0], [])
        self.assertEqual(state["tasks"]["123"]["stage"], "development")

    def test_a_stop_that_says_the_start_was_not_made_is_run_again_as_a_start(self):
        said = "the project's start of the approved plan has not been made for 83 minutes (" + GATE + ") and no lead is seated for it"
        self.assertEqual(refused_step(dict(governor=STOP, stopped=said)), "start")

    def test_a_hold_under_a_seated_lead_and_other_holds_are_left_to_their_own_rules(self):
        state = live_shape()
        state["actions"]["l123"].update(status="acknowledged", disposition=None)
        with patch.object(dispatch_wait, "idle", return_value=True):
            self.assertEqual(swept(state, 100 + dispatch_wait.OVERDUE, LaunchHeld(GATE))[0], [(123, "free")])
        state = live_shape()
        state["tasks"]["123"]["dispatchWait"]["reason"] = "task belongs to Sprint 1; selected iteration is Sprint 2"
        self.assertEqual(swept(state, 100 + dispatch_wait.OVERDUE, LaunchHeld("task belongs to Sprint 1; selected iteration is Sprint 2"))[0], [])


if __name__ == "__main__":
    unittest.main()
