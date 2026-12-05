import unittest
from kit.runtime.context import recovery_brief, stop_guidance
from kit.runtime.dispatch import new_state, reserve, acknowledge, settle, Refused


class ContextTests(unittest.TestCase):
    def test_stopped_plan_has_one_next_action_for_the_current_candidate(self):
        state = new_state("example")
        state["actions"]["r"] = {"plan": "old"}
        task = dict(active=None, stage="plan", candidatePlan="old", reviewStop=dict(stage="plan",receipt="r",finding="f"))
        state["tasks"] = {"4": task}
        def next_step():
            return recovery_brief(state)["review_stops"][0]["next"]
        self.assertEqual(next_step(), "submit-corrected-plan")
        task.update(candidatePlan="new",adjudicatedCandidate="old",reviewRoute="owner")
        self.assertEqual(next_step(), "await-governor-receipt")
        task["adjudicatedCandidate"] = "new"
        self.assertEqual(next_step(), "route-owner-decision")
        task.update(reviewPermit=dict(receipt="r",candidate="new"))
        self.assertEqual(next_step(), "dispatch-approved-candidate")
        task["stage"] = "owner-decision"
        self.assertEqual(stop_guidance(state,4)["next"], "route-owner-decision")

    def test_bounded_recoverable_identity(self):
        s = new_state("abc")
        s["epoch"] = 1
        for n in range(1, 15):
            reserve(s, n, "plan", "send", 1)
        brief = recovery_brief(s, attention=["A", "A", "B"], limit=2)
        self.assertEqual(brief["open_count"], 14)
        self.assertEqual([a["issue"] for a in brief["open"]], [1, 2])
        self.assertEqual(brief["attention_ids"], ["A", "B"])
        a = brief["open"][0]
        acknowledge(s, a["receipt"], 1, "t1")
        settle(s, a["receipt"], 1, "approved")
        self.assertEqual(recovery_brief(s)["open_count"], 13)

    def test_invalid_limit(self):
        with self.assertRaises(Refused):
            recovery_brief(new_state("abc"), limit=0)

    def test_recovery_between_dispatches_includes_waiting_tasks_and_uncertain_jobs(self):
        state = new_state("abc")
        state["tasks"] = {
            "7": {"active": None, "stage": "owner-decision"},
            "2": {"active": None, "stage": "development", "criteria": ["private"]},
            "3": {"active": "in-flight", "stage": "qa"},
        }
        state["jobs"] = {"first": {"state": "complete"}, "second": {"state": "reserved"}}
        brief = recovery_brief(state, limit=1)
        self.assertEqual(brief["waiting_task_count"], 2)
        self.assertEqual(brief["waiting_tasks"], [{"issue": 2, "stage": "development"}])
        self.assertEqual(brief["pending_job_slots"], ["second"])
        self.assertNotIn("private", str(brief))
        state["landedTasks"] = {"2": {"status":"Done"}}
        self.assertEqual(recovery_brief(state)["waiting_tasks"],[{"issue":7,"stage":"owner-decision"}])
