"""A dispatch the process holds is a named wait that frees its seat; a refusal that is no hold stops in the pass."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from kit.runtime import dispatch_wait, places
from kit.runtime.admission import FilesHeld, LaunchHeld
from kit.runtime.broker import CapacityFull
from kit.runtime.dispatch import BudgetExhausted, Refused
from kit.runtime.stop_rulings import STOP
from test_refused_handoff import Store, idle_team, refuse

MOVED = "task belongs to Sprint 1; selected iteration is Sprint 2"


def channel(state):
    return SimpleNamespace(store=Store(state), enabled=lambda: True, cfg=dict(worktree="/w"), broker=SimpleNamespace())


def swept(state, now, error, said):
    """One pass over a project whose seated lead has no step, with the admission answering `error`."""
    with patch.object(dispatch_wait, "idle", return_value=True), \
            patch("kit.runtime.director_channel.bound_stage", return_value="plan"), \
            patch("kit.runtime.director_channel.dispatch_error", return_value=error):
        return dispatch_wait.sweep(channel(state), clock=lambda: now, out=said.append, close=lambda *a: None, closed=lambda *a: False)


class HeldDispatchTests(unittest.TestCase):
    def test_a_hold_is_recorded_and_a_spent_stage_or_an_adopted_refusal_stops_in_the_pass(self):
        done, state = refuse(idle_team(), LaunchHeld(MOVED))
        wait = state["tasks"]["432"]["dispatchWait"]
        self.assertFalse(done)
        self.assertEqual((wait["kind"], wait["reason"], wait["at"], wait["since"], state["tasks"]["432"]["stage"]),
                         ("gate", MOVED, "dispatch", 50, "plan"))
        self.assertEqual(state["actions"]["lead"]["status"], "acknowledged")
        # A stage with no turn left has no step for anyone, whatever the lead was following: the Governor has it.
        said = []
        following = dict(stage="plan", role="plan-reviewer", nextAction=dict(next="dispatch-review-of-delivered-head"))
        done, state = refuse(idle_team(), BudgetExhausted("stage has no turn left"), owed=following, said=said)
        self.assertTrue(done)
        self.assertEqual(state["tasks"]["432"]["ownerDecision"]["governor"], STOP)
        self.assertIn("no turn left", said[0])
        self.assertNotIn("defect", said[0])
        # An existing pull request with no registered Task is stopped the same way.
        adopted = idle_team()
        adopted["migrationInventory"] = {"432": dict(next="resume-existing-pr", pr=7, head="a" * 40)}
        del adopted["tasks"]["432"]
        done, state = refuse(adopted, Refused("existing PR evidence is delegated to QA"), role="qa-role",
                             owed=dict(stage="qa", role="qa-role", nextAction=None))
        self.assertTrue(done)
        entry = state["migrationInventory"]["432"]
        self.assertEqual((entry["ownerDecision"]["governor"], entry["ownerDecision"]["stage"]), (STOP, "qa"))
        self.assertEqual(state["actions"]["lead"]["disposition"], "owner-decision")

    def test_a_hold_that_stands_frees_the_seat_and_the_task_is_seated_again_when_it_lifts(self):
        state, said = idle_team(), []
        self.assertEqual(swept(state, 100, LaunchHeld(MOVED), said), [(432, "note")])
        self.assertEqual(swept(state, 100 + dispatch_wait.GRACE - 1, LaunchHeld(MOVED), said), [])
        self.assertEqual(state["actions"]["lead"]["status"], "acknowledged")
        self.assertEqual(swept(state, 100 + dispatch_wait.GRACE, LaunchHeld(MOVED), said), [(432, "free")])
        lead, task = state["actions"]["lead"], state["tasks"]["432"]
        self.assertEqual((lead["status"], lead["disposition"], lead["dispatchWait"]), ("settled", "interrupted", MOVED))
        self.assertEqual((task["stage"], task["slotWait"], task["dispatchWait"]["since"]), ("plan", 400, 100))
        # It takes no seat while the hold stands, and what the places command says names the hold.
        self.assertTrue(dispatch_wait.unseated(state, 432))
        self.assertEqual(places.line_up(state), [])
        with patch("kit.runtime.director_channel.bound_stage", return_value="plan"), \
                patch("kit.runtime.director_channel.dispatch_error", return_value=LaunchHeld(MOVED)):
            self.assertIsInstance(dispatch_wait.seat_refusal(channel(state), state, 432), CapacityFull)
        self.assertIn(MOVED, dispatch_wait.place_note(task))
        self.assertEqual(swept(state, 900, LaunchHeld(MOVED), said), [])
        # A hold that has stood an hour is a defect line of the places command, pull request or not.
        rows = places.places(dict(project={}), state, [], now=100 + dispatch_wait.OVERDUE - 1)
        self.assertEqual([(row["pr"], row["issue"], row["place"], row["defect"]) for row in rows], [(None, 432, "held", False)])
        late = places.places(dict(project={}), state, [], now=100 + dispatch_wait.OVERDUE)
        self.assertEqual(places.changed(rows, {}), ["Place: Task #432 held: " + dispatch_wait.place_note(task)])
        self.assertEqual(places.changed(late, {}), ["Place defect: Task #432 has been held for over an hour: " + dispatch_wait.place_note(task)])
        # The same admission admits: the wait is dropped and the Task is in the slot queue.
        self.assertEqual(swept(state, 1000, None, said), [(432, "lift")])
        self.assertNotIn("dispatchWait", task)
        self.assertEqual(places.line_up(state), [432])
        self.assertEqual([text.split(":")[0] for text in said],
                         ["Task #432 dispatch is held by the process (task belongs to Sprint 1; selected iteration is Sprint 2)",
                          "Task #432 freed its seat", "Task #432 no longer waits on a held dispatch"])

    def test_an_adopted_pull_request_leaves_its_hold_only_when_its_gate_admits_or_its_state_changes(self):
        entry = dict(next="resume-existing-pr", pr=7, head="a" * 40)
        state = dict(project="r", epoch=1, actions={}, issueTeams={}, tasks={}, migrationInventory={"432": entry})
        asked = []
        def check(issue):
            asked.append(issue)
            if len(asked) < 3:
                raise LaunchHeld(MOVED)
        live = channel(state)
        live.broker.check_iteration = check
        said = []
        sweep = lambda now: dispatch_wait.sweep(live, clock=lambda: now, out=said.append, close=lambda *a: None, closed=lambda *a: False)
        for reason in ("launch held by cpu", MOVED):
            self.assertTrue(dispatch_wait.note(state, 432, "gate", reason, 100))
        live.store.state = state
        marked = state["migrationInventory"]["432"]["dispatchWait"]["mark"]
        # Hours later the gate still refuses: the hold stands, named, and no lead is seated to try it.
        self.assertEqual([sweep(100 + 7200), sweep(100 + 7260)], [[], []])
        self.assertTrue(dispatch_wait.unseated(live.store.state, 432) and dispatch_wait.overdue(live.store.state["migrationInventory"]["432"], 7300))
        self.assertEqual(sweep(100 + 7320), [(432, "lift")])
        self.assertIn("the gate that held it admits now", said[0])
        # A gate that cannot be asked again keeps the hold until the pull request itself changes.
        other = dict(entry, dispatchWait=dict(kind="gate", reason="launch held by cpu", at="dispatch", since=100,
                                              mark=marked))
        self.assertIsNone(dispatch_wait.entry_admits(live, dict(state, migrationInventory={"432": other}), 432, other["dispatchWait"]))
        moved = dict(other, head="b" * 40)
        self.assertEqual(dispatch_wait.entry_admits(live, dict(state, migrationInventory={"432": moved}), 432, moved["dispatchWait"]),
                         "the pull request's state changed since")

    def test_the_bound_counts_from_the_last_move_and_a_review_that_is_out_keeps_the_seat(self):
        held = "Task #432 under Requirement #32 requires await-requirement-review"
        state, said = idle_team(), []
        state["actions"]["review"] = dict(id="review", issue=32, stage="requirement-review", status="acknowledged", epoch=3,
                                          acknowledgedAt=90)
        self.assertEqual(swept(state, 100, LaunchHeld(held), said), [(432, "note")])
        wait = state["tasks"]["432"]["dispatchWait"]
        self.assertTrue(dispatch_wait.moving(state, wait))
        # The review of the Requirement the hold names is out: the seat is kept however long that takes.
        self.assertEqual(swept(state, 100 + 8 * dispatch_wait.GRACE, LaunchHeld(held), said), [])
        state["actions"]["review"].update(status="settled", disposition="approved", settledAt=5000)
        self.assertEqual((dispatch_wait.moving(state, wait), dispatch_wait.stood_since(state, 432, wait)), (False, 5000))
        self.assertEqual(swept(state, 5000 + dispatch_wait.GRACE - 1, LaunchHeld(held), said), [])
        self.assertEqual(swept(state, 5000 + dispatch_wait.GRACE, LaunchHeld(held), said), [(432, "free")])
        # A seated Task whose stage has no turn left goes to the Governor in the pass that sees it.
        spent = idle_team()
        self.assertEqual(swept(spent, 100, BudgetExhausted("stage limit reached"), said), [(432, "stop")])
        self.assertEqual((spent["tasks"]["432"]["ownerDecision"]["governor"], spent["actions"]["lead"]["disposition"]),
                         (STOP, "owner-decision"))
        # A turn of the Task reserved after the hold was seen means a dispatch got through: the wait is dropped.
        state = idle_team()
        swept(state, 100, LaunchHeld(MOVED), said)
        state["actions"]["next"] = dict(id="next", issue=432, stage="plan", status="reserved", epoch=3, reservedAt=150)
        self.assertEqual(swept(state, 160, LaunchHeld(MOVED), said), [(432, "lift")])

    def test_a_gate_that_refuses_the_lead_itself_is_the_same_wait_and_a_repeated_hold_frees_the_seat(self):
        self.assertEqual([dispatch_wait.kind(error) for error in (LaunchHeld("x"), FilesHeld("x", []), CapacityFull("x"), Refused("x"))],
                         ["gate", None, "capacity", None])
        state, said = idle_team(), []
        state["actions"]["lead"].update(status="settled", disposition="interrupted")
        desk = channel(state)
        self.assertTrue(dispatch_wait.note_refusal(desk, 432, LaunchHeld(MOVED), at="admission", clock=lambda: 10, out=said.append))
        self.assertTrue(dispatch_wait.note_refusal(desk, 432, CapacityFull("project issue cap reached"), at="admission", out=said.append))
        self.assertEqual((state["tasks"]["432"]["dispatchWait"]["at"], len(said)), ("admission", 1))
        self.assertFalse(dispatch_wait.note_refusal(desk, 432, Refused("stage is not eligible")))
        # A lead whose dispatch is refused again on a hold that has stood its grace is stood down in that pass.
        state = idle_team()
        desk = channel(state)
        with patch("kit.runtime.owner_stop.close_lead") as close:
            dispatch_wait.note_refusal(desk, 432, LaunchHeld(MOVED), clock=lambda: 10, out=said.append)
            dispatch_wait.note_refusal(desk, 432, LaunchHeld(MOVED), clock=lambda: 20, out=said.append)
            self.assertEqual(state["actions"]["lead"]["status"], "acknowledged")
            dispatch_wait.note_refusal(desk, 432, LaunchHeld(MOVED), clock=lambda: 40 + dispatch_wait.GRACE, out=said.append)
        self.assertEqual((state["actions"]["lead"]["status"], close.call_count), ("settled", 1))


if __name__ == "__main__":
    unittest.main()



class RecordedStopHoldTests(unittest.TestCase):
    def test_a_recorded_stop_no_step_answers_ends_in_a_ruling_once_its_seat_is_freed(self):
        from kit.runtime.reviews import ReviewStopped
        state, said, stop = idle_team(), [], ReviewStopped("stage has a recorded stop")
        self.assertEqual(swept(state, 100, stop, said), [(432, "note")])
        self.assertEqual(swept(state, 100 + dispatch_wait.GRACE, stop, said), [(432, "free")])
        self.assertEqual(swept(state, 100 + dispatch_wait.GRACE + 1, stop, said), [(432, "park")])
        task = state["tasks"]["432"]
        self.assertEqual((task["stage"], task["ownerDecision"]["governor"], task["ownerDecision"]["stage"]),
                         ("owner-decision", STOP, "plan"))
        self.assertNotIn("dispatchWait", task)
        self.assertEqual(state["actions"]["lead"]["disposition"], "interrupted")
        self.assertIn("recorded stop that no step answers", said[-1])
        self.assertEqual(swept(state, 1000, stop, said), [])

    def test_a_held_task_whose_issue_its_owner_closed_is_finished_with_one_line(self):
        state, said, closed = idle_team(), [], []
        self.assertEqual(swept(state, 100, LaunchHeld(MOVED), said), [(432, "note")])
        task = state["tasks"]["432"]
        task["launchAdmission"] = dict(writeFiles=["a.py"])
        live = channel(state)
        self.assertEqual(dispatch_wait.sweep(live, clock=lambda: 200, out=said.append, close=lambda *a: closed.append(a), closed=lambda *a: True),
                         [(432, "finished")])
        self.assertEqual((task["stage"], state["landedTasks"]["432"]["status"], task["launchAdmission"]["writeFiles"]),
                         ("done", "closed-by-owner", []))
        self.assertNotIn("dispatchWait", task)
        self.assertEqual((state["actions"]["lead"]["status"], len(closed)), ("settled", 1))
        self.assertEqual(sum("finished by its owner" in text for text in said), 1)
        self.assertEqual(places.places(dict(project={}), state, [], now=300), [])
        self.assertEqual(dispatch_wait.sweep(live, clock=lambda: 300, out=said.append, close=lambda *a: None, closed=lambda *a: True), [])


class SeatAskedAgain(unittest.TestCase):
    """A recorded wait never refuses a seat by itself: the hold is asked again where the lead is seated."""

    def test_a_wait_from_the_admission_is_dropped_and_a_dispatch_hold_is_asked_again(self):
        def held(at):
            state = idle_team()
            state["actions"]["lead"].update(status="settled", disposition="interrupted")
            state["tasks"]["432"]["dispatchWait"] = dict(kind="gate", reason="old words", since=1, at=at)
            return state
        def asked(state, answer):
            with patch("kit.runtime.director_channel.bound_stage", return_value="plan"), \
                    patch("kit.runtime.director_channel.dispatch_error", return_value=answer):
                return dispatch_wait.seat_refusal(channel(state), state, 432)
        state = held("admission")
        self.assertIsNone(asked(state, LaunchHeld("not asked here")))
        self.assertNotIn("dispatchWait", state["tasks"]["432"])
        state = held("dispatch")
        self.assertIn("new words", str(asked(state, LaunchHeld("new words"))))
        self.assertIn("dispatchWait", state["tasks"]["432"])
        self.assertIsNone(asked(state, None))
        self.assertNotIn("dispatchWait", state["tasks"]["432"])
