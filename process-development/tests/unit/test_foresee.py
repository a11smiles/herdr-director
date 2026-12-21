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


class UnderWorkTests(unittest.TestCase):
    def test_each_task_under_work_names_who_it_waits_on_and_since_when(self):
        state = idle_team()
        task = state["tasks"]["432"]
        for key, stage in (("123", "owner-decision"), ("456", "owner-decision"), ("789", "publish-task-pr")):
            state["tasks"][key] = dict(stage=stage)
        state["tasks"]["123"]["ownerDecision"] = dict(waitsOn=[31, 32], at=900, reason="asks the owner")
        state["tasks"]["456"]["ownerDecision"] = dict(waitsOnTasks=[789], at=910, reason="blocked")
        state["tasks"]["432"].update(stage="owner-decision", ownerDecision=dict(governor="stop", at=920, reason="a defect"))
        rows = {row["issue"]: row for row in foresee.waiting(state, 1000)}
        self.assertEqual([(rows[n]["who"], rows[n]["since"]) for n in (123, 456, 432)],
                         [("Question #31, #32", 900), ("Task #789", 910), ("process", 920)])
        self.assertEqual((rows[789]["who"], rows[789]["reason"]), ("process", "the process takes its publish-task-pr step itself"))
        state["tasks"]["123"].pop("ownerDecision")
        self.assertEqual(foresee.waiting(state, 1000)[0]["who"], "owner")
        self.assertEqual(task["stage"], "owner-decision")

    def test_an_existing_pr_reviewed_and_ready_on_its_head_is_no_wait_row_and_no_fault(self):
        head = "d" * 40
        state = idle_team()
        state["migrationInventory"] = {"413": dict(next="resume-existing-pr", pr=440, head=head, verifyCompletion=True,
            completionCheck=dict(next="complete", head=head, pr=440, status="Complete"), slotWait=1, slotYielded=1,
            seatYields=[dict(at=1, kind="owed")], ownerDecision=None)}
        self.assertIn(413, [row["issue"] for row in foresee.waiting(state, 99999)])
        state["actions"]["r"] = dict(id="r", stage="delivery-review", disposition="approved", head="c" * 40)
        state["stages"] = {"413/delivery-review": ["r"]}
        self.assertIn(413, [row["issue"] for row in foresee.waiting(state, 99999)])
        state["actions"]["r"]["head"] = head
        rows = foresee.waiting(state, 99999)
        self.assertNotIn(413, [row["issue"] for row in rows])
        found = foresee.under_work(foresee.Copy(state), now=99999)
        self.assertFalse([f for f in found["waitFaults"] if f["issue"] == 413])

    def test_a_finished_task_is_left_out_and_nothing_is_written(self):
        state = idle_team()
        state["tasks"]["456"] = dict(stage="complete")
        state.setdefault("landedTasks", {})["123"] = {}
        state["tasks"]["123"] = dict(stage="plan")
        before = copy.deepcopy(state)
        self.assertEqual([row["issue"] for row in foresee.waiting(state, 1000)], [432])
        self.assertEqual(state, before)
        with self.assertRaisesRegex(Refused, "no state"):
            foresee.under_work(foresee.Copy({}))
        found = foresee.under_work(foresee.Copy(state), now=1000)
        self.assertEqual((found["project"], [row["issue"] for row in found["rows"]]), (state.get("project"), [432]))


if __name__ == "__main__":
    unittest.main()
