"""A Task is queued for a seat, given one, or launched a lead only when its next step is one a team performs now."""
import unittest

from kit.runtime import director, review_wait, seat_yield
from kit.runtime.broker import CapacityFull

HEAD = "b" * 40
FILES = ["src/app.py"]


def task(stage, **extra):
    return dict(dict(stage=stage, slotEpoch=3, slotWait=100, active=None, scope_evidence="e", iterationStart="2026-01-01",
                     publication=dict(pr=900, head=HEAD)), **extra)


def world(**tasks):
    return dict(project="p", epoch=3, owner={}, landedTasks={}, stages={}, slotLent={}, issueTeams={}, actions={},
                tasks={str(key): value for key, value in tasks.items()})


def queue(state):
    return director.slot_queue(state, 1000)


def kept(state, occupied=()):
    return director.kept_slots(state, set(occupied))


def refusal(state, issue):
    return seat_yield.no_team_reason(state, issue, asking=True)


def stood_down(state, issue):
    return review_wait.waits_for_review(state, str(issue), state["tasks"][str(issue)])


def called_back(state, issue):
    return review_wait.returned_to_work(state, str(issue), state["tasks"][str(issue)])


def lead_pass(state, cap, seated):
    """One pass of the broker: every queued Task whose step a team can take is given a free seat, in order. Returns the
    Tasks launched a lead in this pass."""
    launched = []
    for issue in queue(state):
        if len(seated) < cap and not refusal(state, issue):
            seated.add(issue)
            state["tasks"][str(issue)].pop("slotWait")
            launched.append(issue)
    return launched


def lead(issue):
    return {"lead": dict(id="lead", issue=issue, stage="issue-team", status="acknowledged", epoch=3, terminal="t1")}


class ProcessStepTests(unittest.TestCase):
    STEPS = (("adjudicate-delivery-gate", {}),
             ("publish-task-pr", {}),
             ("verify-task-completion", dict(completionCheck=dict(head=HEAD, next="complete", pr=900))),
             ("verify-task-completion", dict(completionCheck=dict(head=HEAD, next="resolve-task-gates", pr=900))),
             ("verify-task-completion", dict(completionCheck=dict(head=HEAD, next="await-task-checks", pr=900))))

    def test_a_task_at_a_process_owned_step_is_never_queued_seated_or_launched(self):
        for stage, extra in self.STEPS:
            with self.subTest(stage=stage, check=extra):
                state = world(**{"1": task(stage, slotYielded=100, seatYields=[dict(kind="process", mark="m")], **extra)})
                self.assertEqual(queue(state), [])
                self.assertTrue(refusal(state, 1))
                self.assertEqual(kept(state), {})
                seated = set()
                self.assertEqual([lead_pass(state, 3, seated) for _ in range(10)], [[]] * 10)
                self.assertEqual(seated, set())

    def test_the_security_review_a_completion_check_asks_for_is_team_work(self):
        state = world(**{"1": task("verify-task-completion", completionCheck=dict(head=HEAD, next="review-task-security", pr=900))})
        self.assertEqual(queue(state), [1])
        self.assertIsNone(refusal(state, 1))

    def test_three_process_steps_leave_the_seats_to_the_two_tasks_with_team_work(self):
        state = world(**{"1": task("adjudicate-delivery-gate"), "2": task("publish-task-pr"),
                         "3": task("verify-task-completion", completionCheck=dict(head=HEAD, next="complete", pr=900)),
                         "4": task("development", slotWait=300, correction="c"), "5": task("development", slotWait=200, correction="c")})
        seated = set()
        self.assertEqual(lead_pass(state, 3, seated), [5, 4])
        self.assertEqual(seated, {4, 5})
        self.assertEqual([lead_pass(state, 3, seated) for _ in range(9)], [[]] * 9)

    def test_a_task_that_gave_its_seat_up_for_files_is_not_seated_while_they_are_held_and_keeps_its_wait(self):
        held = dict(stage="development", slotEpoch=3, active=None, launchAdmission=dict(writeFiles=FILES))
        waiting = task("development", slotWait=500, slotYielded=500, launchAdmission=dict(writeFiles=FILES),
                       seatYields=[dict(kind="files", blockers=[2], mark="m", reason="r")])
        state = world(**{"1": waiting, "2": held})
        seated = set()
        self.assertEqual([lead_pass(state, 3, seated) for _ in range(10)], [[]] * 10)
        self.assertEqual((queue(state), state["tasks"]["1"]["slotWait"]), ([], 500))
        # The holder lets go of the files: the Task joins the queue with the wait it already had.
        state["tasks"]["2"]["stage"] = "complete"
        self.assertEqual(queue(state), [1])
        self.assertEqual(state["tasks"]["1"]["slotWait"], 500)
        self.assertEqual(lead_pass(state, 3, seated), [1])

    def test_a_task_whose_step_becomes_team_work_is_queued_with_its_original_wait(self):
        state = world(**{"1": task("adjudicate-delivery-gate", slotWait=40, slotYielded=40,
                                   seatYields=[dict(kind="process", mark="m")]), "2": task("development", slotWait=90, correction="c")})
        self.assertEqual(queue(state), [2])
        state["tasks"]["1"]["stage"] = "development"
        state["tasks"]["1"]["correction"] = "c"
        self.assertEqual((queue(state), state["tasks"]["1"]["slotWait"]), ([1, 2], 40))


def admitted(state, issue, occupied):
    try:
        director.require_slot(state, set(occupied), 3, issue)
    except CapacityFull as error:
        return str(error)


class BlockerSlotTests(unittest.TestCase):
    def test_no_slot_is_kept_for_a_blocker_at_a_process_step_and_the_queue_heads_are_admitted_in_turn(self):
        state = world(**{"7": task("adjudicate-delivery-gate", slotWait=None),
                         "8": dict(stage="owner-decision", slotEpoch=3, active=None, ownerDecision=dict(waitsOnTasks=[7], question="q")),
                         "9": task("development", slotWait=100, correction="c"), "10": task("development", slotWait=200, correction="c")})
        self.assertEqual((queue(state), kept(state, {1, 2})), ([9, 10], {}))
        self.assertIsNone(admitted(state, 9, {1, 2}))
        self.assertEqual(admitted(state, 10, {1, 2}), "project issue cap reached: the Task waits for the next free team slot")
        self.assertIsNone(admitted(state, 10, {1}))
        # Once the blocker has a step a team takes (the security review), the slot is kept for it again.
        state["tasks"]["7"].update(stage="verify-task-completion", completionCheck=dict(head=HEAD, next="review-task-security", pr=900))
        self.assertEqual(kept(state, {1, 2}), {8: [7]})


class SeatedLeadTests(unittest.TestCase):
    def test_a_seated_lead_whose_task_moved_to_a_process_step_frees_its_seat_at_once(self):
        for stage in ("adjudicate-delivery-gate", "publish-task-pr", "verify-task-completion"):
            with self.subTest(stage=stage):
                state = world(**{"160": task(stage, slotWait=None, completionCheck=dict(head=HEAD, next="complete", pr=900))})
                state["actions"], state["issueTeams"] = lead(160), {"160": "lead"}
                self.assertTrue(stood_down(state, 160))

    def test_a_lead_keeps_its_seat_for_team_work_and_while_one_of_its_turns_is_out(self):
        state = world(**{"160": task("verify-task-completion", slotWait=None, completionCheck=dict(head=HEAD, next="review-task-security", pr=900))})
        state["actions"], state["issueTeams"] = lead(160), {"160": "lead"}
        self.assertFalse(stood_down(state, 160))
        state["tasks"]["160"]["stage"] = "adjudicate-delivery-gate"
        state["actions"]["qa"] = dict(id="qa", issue=160, stage="qa", status="acknowledged", epoch=3)
        self.assertFalse(stood_down(state, 160))

    def test_a_stood_down_task_is_called_back_when_its_step_becomes_team_work(self):
        state = world(**{"160": task("adjudicate-delivery-gate", slotWait=None)})
        state["actions"], state["issueTeams"] = lead(160), {"160": "lead"}
        state["actions"]["lead"]["disposition"] = review_wait.STOOD_DOWN
        self.assertFalse(called_back(state, 160))
        state["tasks"]["160"].update(stage="development", correction="c")
        self.assertTrue(called_back(state, 160))


if __name__ == "__main__":
    unittest.main()
