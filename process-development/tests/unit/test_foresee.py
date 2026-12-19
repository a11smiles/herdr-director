"""The read-only foresight names what would refuse each Task's next gate and who would own it, and writes nothing."""
import copy
import unittest
from unittest.mock import patch

from kit.runtime import foresee, issue_team
from kit.runtime.admission import FilesHeld, LaunchHeld
from kit.runtime.dispatch import BudgetExhausted, LaunchWaits, Refused
from test_refused_handoff import idle_team

CFG = dict(project="o/r", machine="m", worktree="/w", targets={stage: dict(role=stage + "-role") for stage in ("refinement", "plan")})
MOVED = "task belongs to Sprint 1; selected iteration is Sprint 2"


def seen(state, error, step=None):
    """The foresight of this state when the dispatch admission answers `error` and the seated lead owes `step`."""
    with patch.object(issue_team, "owed_step", return_value=step), \
            patch("kit.runtime.seat_yield.process_wait", return_value=dict(step="held step", bound=1800)), \
            patch("kit.runtime.director_channel.bound_stage", return_value="plan"), \
            patch("kit.runtime.director_channel.dispatch_error", return_value=error):
        return {row["issue"]: row for row in foresee.foresee(CFG, state, now=1000)}


class ForesightTests(unittest.TestCase):
    def test_a_seated_task_is_told_what_refuses_its_dispatch_and_who_owns_that(self):
        state = idle_team()
        before = copy.deepcopy(state)
        row = seen(state, LaunchHeld(MOVED))[432]
        self.assertEqual((row["place"], row["kind"], row["stage"], row["turnsOut"]), ("seated", "Task", "plan", []))
        self.assertEqual([(gate["gate"], gate["refused"]) for gate in row["gates"]], [("dispatch plan", MOVED)])
        self.assertIn("a named wait (gate)", row["gates"][0]["owner"])
        self.assertEqual(row["owner"], "the process: held step (seat bound 30 minutes)")
        self.assertEqual(state, before)
        admitted = seen(state, None, step="dispatch plan with process-director dispatch-role 432 plan-role")[432]
        self.assertEqual((admitted["gates"][0]["refused"], admitted["owner"]),
                         (None, "the lead: dispatch plan with process-director dispatch-role 432 plan-role"))
        text = "\n".join(foresee.line(row))
        self.assertIn("#432 Task at plan: seated", text)
        self.assertIn("dispatch plan: REFUSES: " + MOVED, text)

    def test_each_kind_of_refusal_names_its_owner_and_a_gate_that_writes_is_refused(self):
        owners = [foresee.owner_of(error) for error in (None, BudgetExhausted("x"), FilesHeld("x", []), LaunchWaits("x"),
                                                        LaunchHeld("x"), Refused("x"), KeyError("x"))]
        self.assertIsNone(owners[0])
        for found, word in zip(owners[1:], ("the Governor: the Task is stopped", "queued", "delayed", "a named wait", "same-pass stop", "could not be read")):
            self.assertIn(word, found)
        with self.assertRaisesRegex(Refused, "read-only"):
            foresee.Copy({}).append("foresee", {})

    def test_a_parked_task_names_what_it_waits_for_and_an_unseated_one_its_lead_admission(self):
        state = idle_team()
        state["tasks"]["432"].update(stage="owner-decision", ownerDecision=dict(governor="stop", reason="two leads left it", defect=True))
        row = seen(state, None)[432]
        self.assertEqual((row["place"], row["gates"]), ("parked", []))
        self.assertIn("waits for the Governor (process defect): two leads left it", row["owner"])
        loose = idle_team()
        loose["actions"]["lead"].update(status="settled", disposition="interrupted")
        with patch.object(foresee, "lead_admission", return_value=LaunchHeld(MOVED)):
            row = seen(loose, None)[432]
        self.assertEqual([(gate["gate"], gate["refused"]) for gate in row["gates"]], [("lead admission", MOVED), ("dispatch plan", None)])
        self.assertIn("a named wait", row["owner"])


if __name__ == "__main__":
    unittest.main()
